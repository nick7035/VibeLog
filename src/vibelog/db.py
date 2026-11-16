"""SQLite 연결, 마이그레이션, Hook용 프로젝트 레지스트리 (PRD 8장).

- 경로는 호출 시점에 계산한다: `%LOCALAPPDATA%\\VibeLog\\`.
- 마이그레이션은 `migrations/NNN_*.sql`을 번호순으로 적용하고 `PRAGMA user_version`에 번호를 남긴다.
- Hook은 DB를 읽지 않으므로, 프로젝트가 바뀔 때마다 `projects.json`을 다시 쓴다 (형식은 hook.py docstring).
- 데이터 정리: `session_notes`·`delete_note`·`delete_session`·`delete_spool` (forget), `export_data` (export).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from ulid import ULID

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
_MIGRATION_NAME = re.compile(r"^(\d{3})_.+\.sql$")
EXPORT_TABLES = ("projects", "sessions", "turns", "events", "file_changes", "notes", "note_evidence",
                 "troubleshooting")


def home() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "VibeLog"


def db_path() -> Path:
    return home() / "vibelog.db"


def registry_path() -> Path:
    return home() / "projects.json"


def new_id() -> str:
    return str(ULID())


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def connect() -> sqlite3.Connection:
    """DB를 열고 최신 스키마로 맞춘다."""
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


@contextmanager
def open_db() -> Iterator[sqlite3.Connection]:
    """블록이 정상 종료하면 커밋, 예외면 롤백하고, 어느 쪽이든 연결을 닫는다."""
    conn = connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def migrations() -> list[tuple[int, Path]]:
    found = []
    for path in MIGRATIONS.glob("*.sql"):
        m = _MIGRATION_NAME.match(path.name)
        if m:
            found.append((int(m.group(1)), path))
    found.sort()
    numbers = [n for n, _ in found]
    if numbers != list(range(1, len(numbers) + 1)):
        raise RuntimeError(f"마이그레이션 번호가 1부터 연속이 아님: {numbers}")
    return found


def migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, path in migrations():
        if number <= current:
            continue
        sql = path.read_text(encoding="utf-8")
        # executescript는 자체 COMMIT을 하므로 BEGIN/COMMIT을 스크립트 안에 넣어 한 번에 적용한다
        conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {number};\nCOMMIT;")


# ---------- Hook 레지스트리 ----------

def write_registry(conn: sqlite3.Connection) -> None:
    """projects 테이블을 projects.json으로 원자적으로 내보낸다."""
    rows = conn.execute(
        "SELECT id, root_path, capture_enabled, snapshot_enabled FROM projects ORDER BY root_path").fetchall()
    data = {
        "version": 1,
        "projects": [
            {"id": r["id"], "root_path": r["root_path"], "capture_enabled": bool(r["capture_enabled"]),
             "snapshot_enabled": bool(r["snapshot_enabled"])}
            for r in rows
        ],
    }
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ---------- 데이터 정리 (PRD 10장) ----------

def session_notes(conn: sqlite3.Connection, session_id: str) -> list[sqlite3.Row]:
    """세션 내용이 들어간 노트. --since·--commit 노트는 turn_ids로 찾는다 (다른 세션과 섞여 있어도 포함)."""
    turns = {r["id"] for r in conn.execute("SELECT id FROM turns WHERE session_id = ?", (session_id,))}
    found = []
    for row in conn.execute("SELECT * FROM notes ORDER BY created_at").fetchall():
        scope = json.loads(row["scope_json"])
        if scope.get("session_id") == session_id or turns & set(scope.get("turn_ids", [])):
            found.append(row)
    return found


def delete_note(conn: sqlite3.Connection, note_id: str) -> None:
    """노트 행(note_evidence·troubleshooting은 CASCADE)과 로컬 Markdown, 프롬프트 자료 폴더를 지운다."""
    conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
    (home() / "notes" / f"{note_id}.md").unlink(missing_ok=True)
    shutil.rmtree(home() / "tmp" / f"note-{note_id}", ignore_errors=True)


def delete_session(conn: sqlite3.Connection, session_id: str) -> None:
    conn.execute("DELETE FROM file_changes WHERE turn_id IN (SELECT id FROM turns WHERE session_id = ?)", (session_id,))
    conn.execute("DELETE FROM events WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM turns WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


def delete_spool(external_session_id: str) -> int:
    """스풀(처리 실패 폴더 포함)에서 그 세션의 파일을 지운다. 지운 수를 돌려준다."""
    removed = 0
    for path in (home() / "spool").rglob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and (record.get("payload") or {}).get("session_id") == external_session_id:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def export_data(conn: sqlite3.Connection) -> dict:
    """모든 테이블을 JSON으로 옮길 수 있는 dict로. *_json 컬럼은 문자열이 아니라 값으로 풀어 넣는다."""
    data: dict = {"version": 1, "exported_at": now()}
    for table in EXPORT_TABLES:
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for row in rows:
            for column, value in row.items():
                if column.endswith("_json") and value is not None:
                    row[column] = json.loads(value)
        data[table] = rows
    return data
