"""M1 인수 테스트 공용 도우미.

테스트가 전제하는 구현 계약 (M1 구현이 맞춰야 하는 것):

- 데이터 위치는 호출 시점의 `%LOCALAPPDATA%\\VibeLog\\`. 테스트는 LOCALAPPDATA를 tmp로 바꾼다.
  (모듈 import 시점에 경로를 고정하면 안 된다)
- Hook: `python src/vibelog/hook.py --provider claude`, stdin으로 Hook JSON 바이트.
  스풀은 `spool/claude/<ULID>.json` (PRD 5장).
- CLI: `vibelog.cli:app` (typer). `add <경로>`, `pause <경로>`.
- ingest: `vibelog.ingest.run_once()`가 스풀을 한 번 비우고 DB에 반영한다.
- DB: `vibelog.db`, 테이블·컬럼은 PRD 8장.
  sessions.status = 'active' | 'ended', turns.status = 'open' | 'completed'.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "src" / "vibelog" / "hook.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
_TS = re.compile(r"(\d{8}T\d{6}_\d{6})\.json$")


# ---------- fixture JSON ----------

def load_fixture(name: str, provider: str = "claude", **overrides) -> dict:
    """실제 Hook 샘플을 읽고, 필요한 필드(주로 cwd)만 바꾼다."""
    data = json.loads((FIXTURES / provider / name).read_text(encoding="utf-8"))
    data.update(overrides)
    return data


def session_fixtures(session_prefix: str, start: str = "", end: str = "~",
                     provider: str = "claude") -> list[str]:
    """한 세션의 fixture 파일명을 수집 시각 순으로 돌려준다. start/end는 파일명 시각(포함)."""
    picked = []
    for path in (FIXTURES / provider).glob("*.json"):
        m = _TS.search(path.name)
        if not m or not (start <= m.group(1) <= end):
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("session_id", "").startswith(session_prefix):
            picked.append((m.group(1), path.name))
    return [name for _, name in sorted(picked)]


# ---------- 환경 ----------

@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """%LOCALAPPDATA%\\VibeLog 를 tmp 아래로 격리한다."""
    local = tmp_path / "localappdata"
    local.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("VIBELOG_DISABLE", raising=False)
    return local / "VibeLog"


def git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-c", "user.name=vibelog-test", "-c", "user.email=test@example.invalid",
         "-c", "core.autocrlf=false", *args],
        cwd=cwd, shell=False, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return out.stdout.strip()


def make_repo(path: Path, n_files: int = 1) -> Path:
    """첫 커밋이 있는 테스트용 Git 리포. (사용자 리포가 아니라 tmp 안의 리포다)"""
    path.mkdir(parents=True)
    git(path, "init", "-q")
    for i in range(n_files):
        sub = path / f"pkg{i // 50}"
        sub.mkdir(exist_ok=True)
        (sub / f"mod{i}.py").write_text(f"VALUE = {i}\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    return path


# ---------- 실행 ----------

def run_hook(payload: dict | bytes, env_extra: dict | None = None, provider: str = "claude") -> subprocess.CompletedProcess:
    """hook.py를 실제 CLI처럼 별도 프로세스로 실행한다."""
    data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    env = os.environ.copy()
    env.pop("VIBELOG_DISABLE", None)
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(HOOK), "--provider", provider],
        input=data, capture_output=True, env=env, shell=False, timeout=10,
    )


def run_hooks(names: list[str], cwd: Path) -> None:
    for name in names:
        result = run_hook(load_fixture(name, cwd=str(cwd)))
        assert result.returncode == 0, name


def cli(*args: str, input: str | None = None):
    from typer.testing import CliRunner
    from vibelog.cli import app

    result = CliRunner().invoke(app, list(args), input=input)
    assert result.exit_code == 0, result.output
    return result


def ingest() -> None:
    from vibelog import ingest as ingest_mod

    ingest_mod.run_once()


# ---------- 관찰 ----------

def spool_files(home: Path, provider: str = "claude") -> list[Path]:
    d = home / "spool" / provider
    return sorted(d.glob("*.json")) if d.is_dir() else []


def db(home: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(home / "vibelog.db")
    conn.row_factory = sqlite3.Row
    return conn


def same_path(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(Path(a).resolve()) == os.path.normcase(Path(b).resolve())
