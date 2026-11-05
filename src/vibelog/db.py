"""SQLite 연결, 마이그레이션, Hook용 프로젝트 레지스트리 (PRD 8장).

- 경로는 호출 시점에 계산한다: `%LOCALAPPDATA%\\VibeLog\\`.
- 마이그레이션은 `migrations/NNN_*.sql`을 번호순으로 적용하고 `PRAGMA user_version`에 번호를 남긴다.
- Hook은 DB를 읽지 않으므로, 프로젝트가 바뀔 때마다 `projects.json`을 다시 쓴다 (형식은 hook.py docstring).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from ulid import ULID

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
_MIGRATION_NAME = re.compile(r"^(\d{3})_.+\.sql$")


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
