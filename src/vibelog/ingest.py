"""스풀 → SQLite: 중복 제거, 세션·턴 조립 (PRD 5장).

실행: `pythonw -m vibelog.ingest` (한 번. 작업 스케줄러가 1분마다 실행), `--loop` (interval초마다 반복, 수동용)

규칙:
- 스풀 파일은 파일명(ULID = 수집 순서) 순으로 처리한다. 시간 필드로 정렬하지 않는다.
- source_fingerprint = SHA-256(provider, session_id, event_name, turn 식별자, canonical JSON). 이미 있으면 건너뛴다.
- provider별 정규화는 providers/ (claude: prompt_id, codex: turn_id를 턴 식별자로, agy는 턴 id가 없어 마지막 턴에 붙임).
  Codex(transcript)·agy(tool_response) 명령 종료 코드는 정규화 단계에서 읽어 events.exit_code에 넣는다.
- UserPromptSubmit마다 새 턴(ordinal = 세션의 마지막 번호 + 1). Stop은 턴 완료, SessionEnd는 세션 종료.
  단, 같은 prompt_id의 UserPromptSubmit(작업 중 보낸 메시지)과 `<task-notification>` 알림은 새 턴이 아니다 (_turn 참고).
- 종료된 세션에 이벤트가 다시 오면 같은 세션을 다시 연다 (status=active, ended_at 비움).
- SessionEnd 없이 마지막 이벤트 후 2시간이 지난 세션은 종료로 본다.
- Git 스냅샷·변경 귀속 (PRD 6장): 새 턴의 UserPromptSubmit 트리 → tree_before, Stop 트리 → tree_after.
  Stop마다 그 턴의 file_changes를 다시 계산한다 (알림으로 다시 열린 턴도 중복 없이). 귀속 규칙은 _attribute_turn 참고.
- Stop이 오지 않은 턴(사용자 중단, 재부팅)은 다음 턴·SessionEnd·2시간 종료 처리 때 닫고 변경을 귀속한다 (_close_interrupted).
- 파일 하나가 실패해도 나머지는 계속한다. 실패한 파일은 spool/_failed/<provider>/로 옮기고 logs/ingest.log에 남긴다.
  DB 잠김과 동시 처리 중복은 파일 문제가 아니므로 스풀에 두고 다음 실행에 맡긴다.
- 하루 한 번 보존 기간을 적용한다 (daily_cleanup): payload_json 90일, tmp/note-* 30일, 비정상 종료로 남은 임시 파일.
- 외부로 아무것도 보내지 않는다.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from vibelog import db, snapshot
from vibelog import hook as redact  # 제외 경로·마스킹 규칙은 Hook과 같은 것을 쓴다
from vibelog.providers import agy, claude, codex

PROVIDERS = {"claude": claude.normalize, "codex": codex.normalize, "agy": agy.normalize}
IDLE_END = timedelta(hours=2)
PAYLOAD_DAYS = 90       # PRD 8장 보존 기간
NOTE_TMP_DAYS = 30
LEFTOVER_DAYS = 1       # 이보다 오래된 임시 인덱스·스풀 임시 파일은 쓰는 프로세스가 없다 (Hook timeout 5초)
CLEANUP_INTERVAL_S = 86400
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
                except sqlite3.IntegrityError as e:
                    if "UNIQUE" in str(e):
                        continue  # 다른 ingest와 동시에 처리함. 다음 실행이 중복으로 보고 파일을 지운다
                    _fail(provider, path)
                    continue
                except sqlite3.OperationalError as e:
                    if "locked" in str(e) or "busy" in str(e):
                        log(f"DB가 잠겨 있어 다음 실행으로 미룹니다: {path.name}")
                        return stored
                    _fail(provider, path)
                    continue
                except Exception:
                    _fail(provider, path)
                    continue
                path.unlink(missing_ok=True)
        with conn:
            end_idle_sessions(conn)
        warm_caches(conn)
        daily_cleanup(conn)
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
    turn_id, created = _turn(conn, session["id"], ev)

    conn.execute(
        "INSERT INTO events (id, session_id, turn_id, external_turn_id, event_name, tool_name, payload_json,"
        " source_fingerprint, received_at, exit_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (record["id"], session["id"], turn_id, ev.turn_key, ev.event_name, ev.tool_name,
         json.dumps(payload, ensure_ascii=False), fp, received_at, ev.exit_code),
    )
    _apply_snapshot(conn, session, turn_id, created, ev, record)
    if ev.event_name == "SessionEnd":
        _close_open_turns(conn, session["id"])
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


def _turn(conn, session_id: str, ev) -> tuple[str | None, bool]:
    """(이벤트가 속한 턴 id, 새로 만들었는지). UserPromptSubmit이면 새 턴을 만든다. 맞는 턴이 없으면 None (세션에만 붙는다).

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
            return None, False
        conn.execute("UPDATE turns SET status = 'open' WHERE id = ?", (latest["id"],))
        return latest["id"], False

    if ev.event_name == "UserPromptSubmit" and existing is not None:
        if not ev.is_notification:
            conn.execute("UPDATE turns SET prompt_text = ? WHERE id = ?",
                         (_join(existing["prompt_text"], ev.prompt), existing["id"]))
        return existing["id"], False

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
        return turn_id, True

    if existing is None and (ev.turn_key or ev.follows_latest_turn) and ev.event_name not in SESSION_EVENTS:
        # 작업 중 메시지 뒤에는 UserPromptSubmit 없이 새 prompt_id로 온다 → 진행 중인 마지막 턴에 붙인다.
        # 이 이벤트의 external_turn_id가 남으므로, 같은 prompt_id로 나중에 오는 이벤트도 _find_turn이 이 턴을 찾는다.
        # agy는 턴 id가 아예 없어 도구 실행·Stop을 늘 마지막 턴에 붙인다 (follows_latest_turn).
        existing = conn.execute(
            "SELECT * FROM turns WHERE session_id = ? ORDER BY ordinal DESC LIMIT 1", (session_id,)
        ).fetchone()
    if existing is None:
        return None, False
    if ev.event_name == "Stop":
        conn.execute(
            "UPDATE turns SET status = 'completed', assistant_text = ? WHERE id = ?",
            (_join(existing["assistant_text"], ev.assistant_text), existing["id"]),
        )
    return existing["id"], False


# ---------- Git 스냅샷과 변경 귀속 (PRD 6장) ----------

EDIT_TOOLS = ("Edit", "Write", "MultiEdit")
PATCH_TOOL = "apply_patch"  # Codex: tool_input.command가 패치 전문


@dataclass
class ToolEdit:
    """한 턴에서 Claude Edit/Write/MultiEdit이 한 파일에 한 일."""
    path: str                       # 저장할 경로: 프로젝트 안이면 상대, 밖이면 절대 ('/' 구분자)
    outside: bool
    change_type: str = "modified"
    rewrote: bool = False           # Write: 파일 전체를 새로 씀 → 지워진 줄은 따로 확인할 수 없다
    old_lines: set[str] = field(default_factory=set)
    new_lines: set[str] = field(default_factory=set)
    patches: list[str] = field(default_factory=list)


def _apply_snapshot(conn, session, turn_id: str | None, created: bool, ev, record: dict) -> None:
    snap = record.get("snapshot") or {}
    _disable_if_slow(conn, record.get("project_id"), snap)
    if turn_id is None:
        return
    # cwd가 다른 등록 프로젝트로 바뀐 뒤의 트리는 이 세션 프로젝트의 것이 아니다 (PRD 5장)
    tree = snap.get("tree") if record.get("project_id") == session["project_id"] else None
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (session["project_id"],)).fetchone()

    if ev.event_name == "UserPromptSubmit" and created:
        _close_interrupted(conn, project, session, turn_id, tree)
    if ev.event_name == "UserPromptSubmit" and created and tree:
        conn.execute("UPDATE turns SET tree_before = ? WHERE id = ?", (tree, turn_id))
        _record_user_changes(conn, project, turn_id, tree)
    elif ev.event_name == "Stop":
        if tree:
            conn.execute("UPDATE turns SET tree_after = ? WHERE id = ?", (tree, turn_id))
        _attribute_turn(conn, project, session, turn_id)


def _close_interrupted(conn, project, session, turn_id: str, tree: str | None) -> None:
    """직전 턴이 Stop 없이 끝났으면(사용자 중단) 이번 턴의 시작 트리를 그 턴의 종료 트리로 삼아 닫는다."""
    prev = conn.execute(
        "SELECT p.* FROM turns t JOIN turns p ON p.session_id = t.session_id AND p.ordinal = t.ordinal - 1"
        " WHERE t.id = ?", (turn_id,)).fetchone()
    if prev is None or prev["status"] != "open":
        return
    conn.execute("UPDATE turns SET status = 'completed', tree_after = COALESCE(tree_after, ?) WHERE id = ?",
                 (tree, prev["id"]))
    _attribute_turn(conn, project, session, prev["id"])


def _close_open_turns(conn, session_id: str) -> None:
    """세션이 끝났는데 열린 턴을 닫는다. 종료 트리가 없으므로 변경은 tool_input만으로 남는다."""
    session = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (session["project_id"],)).fetchone()
    for turn in conn.execute("SELECT id FROM turns WHERE session_id = ? AND status = 'open'", (session_id,)).fetchall():
        conn.execute("UPDATE turns SET status = 'completed' WHERE id = ?", (turn["id"],))
        _attribute_turn(conn, project, session, turn["id"])


def _disable_if_slow(conn, project_id: str | None, snap: dict) -> None:
    """warm 스냅샷이 2초를 넘은 프로젝트는 스냅샷을 끄고 tool_input만 근거로 쓴다 (PRD 6장 "큰 리포").

    캐시를 처음 만드는 cold 실행은 원래 느리므로 판정에 쓰지 않는다.
    """
    if not project_id or snap.get("cold"):
        return
    if (snap.get("ms") or 0) <= snapshot.SLOW_MS and snap.get("skipped") != "timeout":
        return
    _disable_snapshots(conn, project_id, f"{snap.get('ms')}ms, {snap.get('skipped') or 'ok'}")


def _disable_snapshots(conn, project_id: str, reason: str) -> None:
    changed = conn.execute(
        "UPDATE projects SET snapshot_enabled = 0 WHERE id = ? AND snapshot_enabled = 1", (project_id,)
    ).rowcount
    if changed:
        db.write_registry(conn)
        log(f"스냅샷이 느려({reason}) 프로젝트 {project_id}의 스냅샷을 껐습니다")


def warm_caches(conn) -> None:
    """스냅샷 캐시가 없는 프로젝트의 캐시를 미리 만든다. Hook이 3초 안에 cold 실행을 못 끝내는 리포도 warm으로 돌게 한다.

    임시 인덱스만 쓰므로 사용자 Git 상태는 그대로다. 만든 트리는 쓰지 않는다 (객체는 .git/objects에 남을 수 있음).
    """
    tmp = db.home() / "tmp"
    for project in conn.execute(
        "SELECT * FROM projects WHERE capture_enabled = 1 AND snapshot_enabled = 1").fetchall():
        root = project["root_path"]
        if Path(snapshot.cache_path(tmp, project["id"])).exists() or not Path(root).is_dir():
            continue
        try:
            result = snapshot.take(root, tmp, project["id"], f"warm-{db.new_id()}", budget=snapshot.WARM_BUDGET_S)
        except (snapshot.SnapshotError, OSError, subprocess.SubprocessError):
            log(f"스냅샷 캐시 준비 실패 ({root})\n{traceback.format_exc()}")
            continue
        if result.get("skipped") == "timeout":
            with conn:
                _disable_snapshots(conn, project["id"], f"캐시 준비 {snapshot.WARM_BUDGET_S:.0f}초 초과")


def _insert_changes(conn, turn_id: str, rows: list[tuple[str, str, str | None, str]]) -> None:
    conn.executemany(
        "INSERT INTO file_changes (id, turn_id, path, change_type, patch, attribution) VALUES (?, ?, ?, ?, ?, ?)",
        [(db.new_id(), turn_id, path, kind, patch, attribution) for path, kind, patch, attribution in rows],
    )


def _tree_diff(project, before: str, after: str) -> list[tuple[str, str, str]]:
    """제외 경로를 뺀 파일별 변경 [(change_type, 상대 경로, 마스킹된 patch)]. git 오류는 기록하고 빈 목록."""
    root = project["root_path"]
    try:
        entries = snapshot.diff(root, before, after)
    except (snapshot.SnapshotError, OSError, subprocess.SubprocessError):
        log(f"트리 비교 실패 ({root} {before[:10]}..{after[:10]})\n{traceback.format_exc()}")
        return []
    extra = redact.load_ignore(root)
    return [(kind, path, redact.mask_text(patch)) for kind, path, patch in entries
            if not redact.is_excluded(path, root, extra)]


def _record_user_changes(conn, project, turn_id: str, tree_before: str) -> None:
    """이전 턴이 끝난 트리와 이번 턴이 시작한 트리의 차이 = 턴 사이 사용자 수정. 이번 턴에 user로 붙인다."""
    turn = conn.execute("SELECT session_id, ordinal FROM turns WHERE id = ?", (turn_id,)).fetchone()
    prev = conn.execute(
        "SELECT tree_after FROM turns WHERE session_id = ? AND ordinal < ? ORDER BY ordinal DESC LIMIT 1",
        (turn["session_id"], turn["ordinal"]),
    ).fetchone()
    if prev is None or not prev["tree_after"] or prev["tree_after"] == tree_before:
        return
    _insert_changes(conn, turn_id, [(path, kind, patch, "user")
                                    for kind, path, patch in _tree_diff(project, prev["tree_after"], tree_before)])


def _attribute_turn(conn, project, session, turn_id: str) -> None:
    """턴의 AI 쪽 file_changes를 다시 만든다 (user 행은 그대로).

    - 스냅샷 diff의 파일: 같은 턴 Edit/Write의 tool_input(Codex는 apply_patch 패치)으로 바뀐 줄이 모두 설명되면 observed,
      아니면 correlated. 같은 리포에서 다른 세션의 턴이 겹쳤으면 correlated 대신 uncertain.
    - 프로젝트 밖 파일, 그리고 스냅샷이 없는 턴(Git 아님, 꺼짐, 실패)의 파일: tool_input만으로 observed.
    """
    conn.execute("DELETE FROM file_changes WHERE turn_id = ? AND attribution != 'user'", (turn_id,))
    turn = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
    edits = _tool_edits(conn, project["root_path"], turn_id)
    has_trees = bool(turn["tree_before"] and turn["tree_after"])

    rows = []
    if has_trees:
        overlap = _overlapping_session(conn, project["id"], session["id"], turn_id)
        for kind, path, patch in _tree_diff(project, turn["tree_before"], turn["tree_after"]):
            edit = edits.get(os.path.normcase(path))
            if edit is not None and _explained(patch, edit):
                attribution = "observed"
            else:
                attribution = "uncertain" if overlap else "correlated"
            rows.append((path, kind, patch, attribution))
    for edit in edits.values():
        if edit.outside or not has_trees:
            rows.append((edit.path, edit.change_type, "\n".join(edit.patches), "observed"))
    _insert_changes(conn, turn_id, rows)


def _tool_edits(conn, root: str, turn_id: str) -> dict[str, ToolEdit]:
    """턴의 성공한 Edit/Write/MultiEdit을 파일별로 모은다. 키는 os.path.normcase(경로). 제외 경로는 뺀다."""
    extra = redact.load_ignore(root)
    edits: dict[str, ToolEdit] = {}
    rows = conn.execute(
        f"SELECT payload_json FROM events WHERE turn_id = ? AND event_name = 'PostToolUse'"
        f" AND tool_name IN ({','.join('?' * (len(EDIT_TOOLS) + 1))}) AND payload_json IS NOT NULL ORDER BY id",
        (turn_id, *EDIT_TOOLS, PATCH_TOOL),
    ).fetchall()
    for row in rows:
        payload = json.loads(row["payload_json"])
        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, dict) or tool_input.get("_vibelog") == "excluded":
            continue
        if payload.get("tool_name") == PATCH_TOOL:
            files = _patch_files(payload)
        else:
            files = _edit_files(payload, tool_input)
        for file_path, change_type, pieces in files:
            full = os.path.abspath(os.path.join(payload.get("cwd") or root, file_path))
            if redact.is_excluded(full, root, extra):
                continue
            try:
                rel = os.path.relpath(full, root)
                outside = rel == ".." or rel.startswith(".." + os.sep)
            except ValueError:  # 다른 드라이브
                outside = True
            path = Path(full).as_posix() if outside else Path(rel).as_posix()

            key = os.path.normcase(path)
            edit = edits.get(key)
            if edit is None:
                edit = edits[key] = ToolEdit(path=path, outside=outside, change_type=change_type)
            for old, new, patch in pieces:
                edit.rewrote |= old is None
                edit.old_lines |= _lines(old or "")
                edit.new_lines |= _lines(new)
                edit.patches.append(patch if patch is not None else "\n".join(difflib.unified_diff(
                    (old or "").splitlines(), new.splitlines(),
                    "/dev/null" if old is None else f"a/{path}", f"b/{path}", lineterm="")))
    return edits


# (경로, change_type, [(이전 텍스트 | None = 전체 새로 씀, 새 텍스트, 저장할 patch | None = difflib으로 만듦)])
EditFile = tuple[str, str, list[tuple[str | None, str, str | None]]]


def _edit_files(payload: dict, tool_input: dict) -> list[EditFile]:
    """Claude Edit/Write/MultiEdit의 tool_input."""
    file_path = tool_input.get("file_path")
    if not isinstance(file_path, str) or not file_path:
        return []
    tool = payload.get("tool_name")
    if tool == "Write":
        pieces = [(None, tool_input.get("content"))]
    elif tool == "MultiEdit":
        pieces = [(e.get("old_string"), e.get("new_string")) for e in tool_input.get("edits") or []
                  if isinstance(e, dict)]
    else:
        pieces = [(tool_input.get("old_string"), tool_input.get("new_string"))]
    response = payload.get("tool_response")
    created = tool == "Write" and isinstance(response, dict) and response.get("type") == "create"
    return [(file_path, "added" if created else "modified",
             [(old if isinstance(old, str) else None, new if isinstance(new, str) else "", None)
              for old, new in pieces])]


_PATCH_FILE = re.compile(r"^\*\*\* (Update|Add|Delete) File: (.+)$")
_PATCH_EXIT = re.compile(r"^Exit code: (\d+)", re.M)
_PATCH_KIND = {"Update": "modified", "Add": "added", "Delete": "deleted"}


def _patch_files(payload: dict) -> list[EditFile]:
    """Codex apply_patch의 패치(tool_input.command)를 파일별로 나눈다. 실패한 패치는 근거로 쓰지 않는다.

    형식: `*** Begin Patch` / `*** Update|Add|Delete File: <경로>` 아래 hunk 줄(' ' 문맥, '-' 지움, '+' 추가) /
    `*** End Patch`. 실사용 샘플로 확인한 것은 Update뿐이다 (2026-11-09, codex-cli 0.167.0).
    """
    response = payload.get("tool_response")
    code = _PATCH_EXIT.search(response) if isinstance(response, str) else None
    if code and code.group(1) != "0":
        return []
    command = (payload.get("tool_input") or {}).get("command")
    if not isinstance(command, str):
        return []
    files: list[EditFile] = []
    current = None  # [경로, 종류, 지운 줄, 추가한 줄, patch 줄]
    for line in command.splitlines() + ["*** End Patch"]:
        if line.startswith("*** Move to: ") and current:  # 이름 바꾸기: 변경은 새 경로에 귀속한다
            current[0] = line.removeprefix("*** Move to: ").strip()
            current[4].append(line)
            continue
        header = _PATCH_FILE.match(line)
        if header or line.startswith("*** End Patch"):
            if current:
                path, kind, removed, added, text = current
                files.append((path, _PATCH_KIND[kind],
                              [(None if kind == "Add" else "\n".join(removed), "\n".join(added), "\n".join(text))]))
            current = [header.group(2).strip(), header.group(1), [], [], [line]] if header else None
            continue
        if current is None:
            continue
        current[4].append(line)
        if line.startswith("-"):
            current[2].append(line[1:])
        elif line.startswith("+"):
            current[3].append(line[1:])
    return files


def _lines(text: str) -> set[str]:
    return {line.strip() for line in text.splitlines() if line.strip()}


def _explained(patch: str, edit: ToolEdit) -> bool:
    """patch의 추가된 줄이 모두 tool_input의 새 내용에, 지워진 줄이 모두 이전 내용에 있으면 True. 공백 차이는 무시."""
    added, removed = [], []
    in_hunk = False
    for line in patch.splitlines():
        if line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            added.append(line[1:].strip())
        elif in_hunk and line.startswith("-"):
            removed.append(line[1:].strip())
    if not all(a in edit.new_lines for a in added if a):
        return False
    return edit.rewrote or all(r in edit.old_lines for r in removed if r)


def _overlapping_session(conn, project_id: str, session_id: str, turn_id: str) -> bool:
    """같은 프로젝트의 다른 세션에 이 턴과 시간이 겹치는 턴이 있으면 True (PRD 6장 Uncertain)."""
    start, end = conn.execute(
        "SELECT MIN(received_at), MAX(received_at) FROM events WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    if start is None:
        return False
    row = conn.execute(
        "SELECT 1 FROM turns t JOIN sessions s ON s.id = t.session_id JOIN events e ON e.turn_id = t.id"
        " WHERE s.project_id = ? AND s.id != ? GROUP BY t.id"
        " HAVING MIN(e.received_at) <= ? AND (MAX(e.received_at) >= ? OR (t.status = 'open' AND s.status = 'active'))"
        " LIMIT 1",
        (project_id, session_id, end, start),
    ).fetchone()
    return row is not None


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
    for r in rows:
        _close_open_turns(conn, r["id"])
    return len(rows)


# ---------- 보존 기간 (PRD 8장) ----------

def daily_cleanup(conn: sqlite3.Connection) -> None:
    """워커가 1분마다 돌아도 정리는 하루 한 번만 한다. 시각은 last_cleanup 파일의 수정 시각으로 안다."""
    marker = db.home() / "last_cleanup"
    if marker.exists() and time.time() - marker.stat().st_mtime < CLEANUP_INTERVAL_S:
        return
    with conn:
        clear_old_payloads(conn)
    remove_old_files()
    marker.touch()


def clear_old_payloads(conn: sqlite3.Connection, now: datetime | None = None) -> int:
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=PAYLOAD_DAYS)).strftime(_TS)
    return conn.execute("UPDATE events SET payload_json = NULL WHERE payload_json IS NOT NULL AND received_at < ?",
                        (cutoff,)).rowcount


def _older_than(path: Path, days: float) -> bool:
    try:
        return time.time() - path.stat().st_mtime > days * 86400
    except OSError:
        return False


def remove_old_files() -> None:
    """지난 노트 자료 폴더와, 비정상 종료(재부팅, Hook timeout)로 남은 임시 파일을 지운다."""
    home = db.home()
    for folder in (home / "tmp").glob("note-*"):
        if _older_than(folder, NOTE_TMP_DAYS):
            shutil.rmtree(folder, ignore_errors=True)
    leftovers = [*(p for p in (home / "tmp").glob("idx-*") if not p.name.startswith("idx-cache-")),
                 *(home / "spool").rglob("*.tmp")]
    for path in leftovers:
        if _older_than(path, LEFTOVER_DAYS):
            path.unlink(missing_ok=True)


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
