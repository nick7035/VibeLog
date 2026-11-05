"""스풀 → SQLite: 중복 제거, 세션·턴 조립 (PRD 5장).

실행: `pythonw -m vibelog.ingest` (한 번. 작업 스케줄러가 1분마다 실행), `--loop` (interval초마다 반복, 수동용)

규칙:
- 스풀 파일은 파일명(ULID = 수집 순서) 순으로 처리한다. 시간 필드로 정렬하지 않는다.
- source_fingerprint = SHA-256(provider, session_id, event_name, turn 식별자, canonical JSON). 이미 있으면 건너뛴다.
- UserPromptSubmit마다 새 턴(ordinal = 세션의 마지막 번호 + 1). Stop은 턴 완료, SessionEnd는 세션 종료.
  단, 같은 prompt_id의 UserPromptSubmit(작업 중 보낸 메시지)과 `<task-notification>` 알림은 새 턴이 아니다 (_turn 참고).
- 종료된 세션에 이벤트가 다시 오면 같은 세션을 다시 연다 (status=active, ended_at 비움).
- SessionEnd 없이 마지막 이벤트 후 2시간이 지난 세션은 종료로 본다.
- 파일 하나가 실패해도 나머지는 계속한다. 실패한 파일은 spool/_failed/<provider>/로 옮기고 logs/ingest.log에 남긴다.
- 외부로 아무것도 보내지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vibelog import db
from vibelog.providers import claude

PROVIDERS = {"claude": claude.normalize}  # codex는 P1. 그 전까지 spool/codex는 건드리지 않는다
IDLE_END = timedelta(hours=2)
SESSION_EVENTS = ("SessionStart", "SessionEnd")  # 턴 밖의 이벤트: prompt_id를 몰라도 마지막 턴에 붙이지 않는다
_TS = "%Y-%m-%dT%H:%M:%SZ"  # hook.py의 received_at 형식과 같게 맞춘다


def fingerprint(provider: str, session_id: str, event_name: str, turn_key: str | None, payload: dict) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    parts = [provider, session_id, event_name, turn_key or "", canonical]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def run_once() -> int:
    """스풀을 한 번 비운다. 새로 저장한 이벤트 수를 돌려준다."""
    stored = 0
    with db.open_db() as conn:
        for provider, normalize in PROVIDERS.items():
            spool = db.home() / "spool" / provider
            if not spool.is_dir():
                continue
            for path in sorted(spool.glob("*.json")):
                try:
                    with conn:
                        stored += ingest_file(conn, provider, normalize, path)
                except FileNotFoundError:
                    continue  # 다른 ingest가 먼저 처리함
                except Exception:
                    _fail(provider, path)
                    continue
                path.unlink(missing_ok=True)
        with conn:
            end_idle_sessions(conn)
    return stored


def ingest_file(conn: sqlite3.Connection, provider: str, normalize, path: Path) -> int:
    return ingest_record(conn, provider, normalize, json.loads(path.read_text(encoding="utf-8")))


def ingest_record(conn: sqlite3.Connection, provider: str, normalize, record: dict) -> int:
    """스풀 기록 하나({id, project_id, received_at, payload})를 DB에 반영한다. 새로 저장했으면 1."""
    payload = record["payload"]
    ev = normalize(payload)
    received_at = record["received_at"]

    fp = fingerprint(provider, ev.session_id, ev.event_name, ev.turn_key, payload)
    if conn.execute("SELECT 1 FROM events WHERE source_fingerprint = ?", (fp,)).fetchone():
        return 0

    session = _session(conn, provider, ev, record, received_at)
    turn_id = _turn(conn, session["id"], ev)

    conn.execute(
        "INSERT INTO events (id, session_id, turn_id, external_turn_id, event_name, tool_name, payload_json,"
        " source_fingerprint, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (record["id"], session["id"], turn_id, ev.turn_key, ev.event_name, ev.tool_name,
         json.dumps(payload, ensure_ascii=False), fp, received_at),
    )
    return 1


def _session(conn, provider, ev, record, received_at) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM sessions WHERE provider = ? AND external_session_id = ?", (provider, ev.session_id)
    ).fetchone()
    if row is None:
        project_id = _project_id(conn, record)
        session_id = db.new_id()
        conn.execute(
            "INSERT INTO sessions (id, project_id, provider, external_session_id, started_at, status)"
            " VALUES (?, ?, ?, ?, ?, 'active')",
            (session_id, project_id, provider, ev.session_id, received_at),
        )
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()

    if ev.event_name == "SessionEnd":
        conn.execute("UPDATE sessions SET status = 'ended', ended_at = ? WHERE id = ?", (received_at, row["id"]))
    elif row["status"] == "ended":
        # --resume / --continue: 같은 session_id면 기존 세션을 다시 연다
        conn.execute("UPDATE sessions SET status = 'active', ended_at = NULL WHERE id = ?", (row["id"],))
    return row


def _project_id(conn, record) -> str:
    project_id = record.get("project_id")
    if project_id and conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
        return project_id
    raise ValueError(f"스풀의 project_id가 DB에 없음: {project_id!r}")


def _join(old: str | None, new: str | None) -> str | None:
    """같은 턴에 텍스트가 여러 번 오면 순서대로 이어 붙인다. 같은 내용은 한 번만."""
    if not new:
        return old
    if not old or old == new or old.endswith("\n\n" + new):
        return old or new
    return f"{old}\n\n{new}"


def _find_turn(conn, session_id: str, turn_key: str | None) -> sqlite3.Row | None:
    """turn_key(prompt_id)가 가리키는 턴. 알림처럼 다른 턴에 이어 붙은 prompt_id도 이벤트 기록으로 찾는다."""
    if not turn_key:
        return None
    row = conn.execute(
        "SELECT t.* FROM events e JOIN turns t ON t.id = e.turn_id"
        " WHERE e.session_id = ? AND e.external_turn_id = ? ORDER BY e.id DESC LIMIT 1",
        (session_id, turn_key),
    ).fetchone()
    return row or conn.execute(
        "SELECT * FROM turns WHERE session_id = ? AND external_turn_id = ? ORDER BY ordinal DESC LIMIT 1",
        (session_id, turn_key),
    ).fetchone()


def _turn(conn, session_id: str, ev) -> str | None:
    """이벤트가 속한 턴 id. UserPromptSubmit이면 새 턴을 만든다. 맞는 턴이 없으면 None (세션에만 붙는다).

    - 작업 중에 보낸 메시지: 같은 prompt_id로 온다 → 같은 턴, 질문 텍스트를 이어 붙인다.
    - 백그라운드 작업 완료 알림: 새 prompt_id로 온다 → 새 턴을 만들지 않고 직전 턴을 다시 연다.
    - 작업 중 메시지 뒤의 도구 실행·Stop: UserPromptSubmit 없이 새 prompt_id로 온다 → 마지막 턴에 붙인다.
    """
    existing = _find_turn(conn, session_id, ev.turn_key)

    if ev.event_name == "UserPromptSubmit" and existing is None and ev.is_notification:
        latest = conn.execute(
            "SELECT * FROM turns WHERE session_id = ? ORDER BY ordinal DESC LIMIT 1", (session_id,)
        ).fetchone()
        if latest is None:
            return None
        conn.execute("UPDATE turns SET status = 'open' WHERE id = ?", (latest["id"],))
        return latest["id"]

    if ev.event_name == "UserPromptSubmit" and existing is not None:
        if not ev.is_notification:
            conn.execute("UPDATE turns SET prompt_text = ? WHERE id = ?",
                         (_join(existing["prompt_text"], ev.prompt), existing["id"]))
        return existing["id"]

    if ev.event_name == "UserPromptSubmit":
        ordinal = conn.execute(
            "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM turns WHERE session_id = ?", (session_id,)
        ).fetchone()[0]
        turn_id = db.new_id()
        conn.execute(
            "INSERT INTO turns (id, session_id, ordinal, external_turn_id, prompt_text, status)"
            " VALUES (?, ?, ?, ?, ?, 'open')",
            (turn_id, session_id, ordinal, ev.turn_key, ev.prompt),
        )
        return turn_id

    if existing is None and ev.turn_key and ev.event_name not in SESSION_EVENTS:
        # 작업 중 메시지 뒤에는 UserPromptSubmit 없이 새 prompt_id로 온다 → 진행 중인 마지막 턴에 붙인다.
        # 이 이벤트의 external_turn_id가 남으므로, 같은 prompt_id로 나중에 오는 이벤트도 _find_turn이 이 턴을 찾는다.
        existing = conn.execute(
            "SELECT * FROM turns WHERE session_id = ? ORDER BY ordinal DESC LIMIT 1", (session_id,)
        ).fetchone()
    if existing is None:
        return None
    if ev.event_name == "Stop":
        conn.execute(
            "UPDATE turns SET status = 'completed', assistant_text = ? WHERE id = ?",
            (_join(existing["assistant_text"], ev.assistant_text), existing["id"]),
        )
    return existing["id"]


def end_idle_sessions(conn: sqlite3.Connection, now: datetime | None = None) -> int:
    """SessionEnd 없이 마지막 이벤트 후 2시간이 지난 세션을 종료로 본다. ended_at은 마지막 이벤트 시각."""
    cutoff = ((now or datetime.now(timezone.utc)) - IDLE_END).strftime(_TS)
    rows = conn.execute(
        "SELECT s.id, MAX(e.received_at) AS last_at FROM sessions s JOIN events e ON e.session_id = s.id"
        " WHERE s.status = 'active' GROUP BY s.id HAVING MAX(e.received_at) < ?",
        (cutoff,),
    ).fetchall()
    conn.executemany("UPDATE sessions SET status = 'ended', ended_at = ? WHERE id = ?",
                     [(r["last_at"], r["id"]) for r in rows])
    return len(rows)


def _fail(provider: str, path: Path) -> None:
    try:
        failed = db.home() / "spool" / "_failed" / provider
        failed.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(failed / path.name))
    except OSError:
        pass
    log(f"스풀 파일 처리 실패: {path.name}\n{traceback.format_exc()}")


def log(message: str) -> None:
    logs = db.home() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    with open(logs / "ingest.log", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} {message}\n")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="vibelog.ingest")
    parser.add_argument("--loop", action="store_true", help="interval초마다 반복 (작업 스케줄러용)")
    parser.add_argument("--interval", type=float, default=10.0)
    args = parser.parse_args(argv)
    while True:
        try:
            run_once()
        except Exception:
            log(f"ingest 실패\n{traceback.format_exc()}")
        if not args.loop:
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
