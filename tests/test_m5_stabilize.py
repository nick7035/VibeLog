"""M5 인수 테스트: 마스킹 강화, 재부팅·중단 복구, 데이터 정리 (PRD 8장, 10장, 11장, 12장).

테스트가 전제하는 구현 계약:
- `vibelog.hook.mask_payload(payload)`: Hook 입력 전체 마스킹. 식별 필드는 최상위에서만 그대로 둔다.
- `vibelog.hook.mentions_excluded(command, base, root, extra)`: 명령에 제외 경로 인자가 있는가.
- `vibelog.ingest.run_once()`: 하루 한 번 `daily_cleanup`을 돈다 (`<home>/last_cleanup`의 수정 시각으로 판단).
- `vibelog forget --session <id> [--notes-only] [--yes]`, `vibelog export [--output <파일>]`, `vibelog move <이전> <새 경로>`.
- `vibelog.cli.task_xml(command)`: 작업 스케줄러 XML.

테스트용 리포는 모두 tmp 안에 만든다. 실제 Notion, `claude -p`, 작업 스케줄러는 호출하지 않는다.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from conftest import cli, db, git, ingest, load_fixture, make_repo, run_hook, same_path, spool_files
from test_m2_snapshot import (A1_EDIT, A1_UPS, A2_STOP, A2_UPS, T1_EDIT, T1_STOP, T1_UPS, apply_edit, changes, hook,
                              hook_edit, write)
from test_m3_note import (FAIL_BASH, Q_END, Q_STOP, Q_UPS, T1_END, bash_event, note_json, only_note, repo_with_prd,
                          run_payload, t1_session, use_claude)
from test_m4_notion import api, hub, note_mod, published, session_id  # noqa: F401 (pytest fixture)

GREP = {"mode": "content", "numFiles": 0, "filenames": [], "numLines": 2}


def invoke(*args: str, input: str | None = None):
    from vibelog.cli import app

    return CliRunner().invoke(app, list(args), input=input)


def spool_text(home: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in spool_files(home))


def count(home: Path, table: str) -> int:
    conn = db(home)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def age(path: Path, days: float) -> None:
    then = time.time() - days * 86400
    os.utime(path, (then, then))


def backdate_events(home: Path, days: int) -> None:
    stamp = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = db(home)
    with conn:
        conn.execute("UPDATE events SET received_at = ?", (stamp,))
    conn.close()


# ---------- 마스킹 강화 ----------

@pytest.mark.parametrize("text, secret", [
    ("aws_secret_access_key = wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMIK7MDENGbPxRfiCYEXAMPLEKEY"),
    ("DB_PASSWORD_PROD=hunter2hunter2", "hunter2hunter2"),
    ('{\\"password\\":\\"hunter2hunter2\\"}', "hunter2hunter2"),
    ("NOTION_TOKEN=plainvalue1234", "plainvalue1234"),
    ('"private_key_id": "0123abcd"', "0123abcd"),
    ("postgres://admin:s3cretpw@db.example.com:5432/app", "s3cretpw"),
    ("Authorization: Bearer abcdEFGH1234ijklMNOP5678", "abcdEFGH1234ijklMNOP5678"),
    ("토큰 ghp_A1b2C3d4E5A1b2C3d4E5A1b2C3d4E5A1b2C3d4E5이 출력됨", "ghp_A1b2C3d4E5A1b2C3d4E5A1b2C3d4E5A1b2C3d4E5"),
    ("키는sk-ant-api03-abcdefghijklmnopqrstuv입니다", "abcdefghijklmnopqrstuv"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9P", "dozjgNryP4J3jVmNHl0w5N"),
])
def test_mask_catches_more_secret_shapes(text, secret):
    from vibelog import hook as redact

    assert secret not in redact.mask_text(text)


@pytest.mark.parametrize("text", [
    "token = get_token()",
    "def setup(hub: str, token: str) -> dict:",
    "https://developers.notion.com/reference/request-limits",
    'headers={"Authorization": f"Bearer {token}"}',
    "input_tokens: 1234",
    "test_hook_runs_under_300ms_on_500_file_repo_and_more_words",
    # 실제 DB에서 오탐으로 나온 것들
    'T1_BASH = "PostToolUse_Bash_20261104T155827_976661.json"',
    'SECRET_PATTERNS = [',
    '_PATH_TOKEN = re.compile(r"x")',
    '_SECRET_NAME = (r"x"',
])
def test_mask_leaves_ordinary_code_alone(text):
    from vibelog import hook as redact

    assert redact.mask_text(text) == text


def test_structural_keys_are_exempt_only_at_top_level():
    from vibelog import hook as redact

    token = "ghp_" + "aB3dE5gH7jK9" * 3
    masked = redact.mask_payload({
        "session_id": "s-1", "source": "startup",
        "tool_input": {"source": token, "model": token},
        "tool_response": [{"reason": token}],
    })
    assert masked["session_id"] == "s-1" and masked["source"] == "startup"
    assert token not in json.dumps(masked)


def test_value_under_sensitive_key_is_masked():
    from vibelog import hook as redact

    masked = redact.mask_payload({"tool_input": {"env": {"API_KEY": "plain", "password": "hunter2"}, "count": 3}})
    assert masked["tool_input"]["env"] == {"API_KEY": "[REDACTED]", "password": "[REDACTED]"}
    assert masked["tool_input"]["count"] == 3


@pytest.mark.parametrize("unit", ["a.", "a-", "aB3dE5gH", "password", "x=1;", "secret=a.", "TOKEN"])
def test_masking_one_megabyte_stays_fast(unit):
    """Hook timeout이 5초다. 정규식이 입력 크기에 제곱으로 느려지면 이벤트가 조용히 사라진다."""
    from vibelog import hook as redact

    text = unit * (1_000_000 // len(unit))
    start = time.perf_counter()
    redact.mask_text(text)
    assert time.perf_counter() - start < 2


def test_bash_reading_env_file_keeps_output_out_of_spool(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    run_payload(bash_event(proj, "cat .env", "DB_HOST=internal-host-value\n"))

    text = spool_text(home)
    assert "internal-host-value" not in text
    assert "cat .env" in text


def test_failed_command_on_excluded_file_keeps_error_out_of_spool(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    run_payload(bash_event(proj, "Get-Content config\\secrets.yaml", "line: internal-host-value", failed=True))

    assert "internal-host-value" not in spool_text(home)


def test_heredoc_into_env_file_keeps_body_out_of_spool(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    run_payload(bash_event(proj, "cat > .env <<'EOF'\nDB_HOST=internal-host-value\nEOF", ""))

    text = spool_text(home)
    assert "internal-host-value" not in text
    assert "cat > .env" in text


def test_ordinary_command_output_is_kept(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    run_payload(bash_event(proj, "curl https://example.com/dist/app.js && python tests/run.py", "ordinary-output"))

    assert "ordinary-output" in spool_text(home)


def test_failed_edit_on_excluded_file_drops_error(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    t1 = load_fixture(T1_EDIT)
    payload = load_fixture(FAIL_BASH, cwd=str(proj), session_id=t1["session_id"], prompt_id=t1["prompt_id"],
                           tool_name="Edit", tool_input={"file_path": str(proj / ".env"), "old_string": "a"},
                           error="String not found: internal-host-value")
    run_payload(payload)

    assert "internal-host-value" not in spool_text(home)


def test_grep_lines_from_excluded_files_are_dropped(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    payload = load_fixture(T1_EDIT, cwd=str(proj), tool_name="Grep",
                           tool_input={"pattern": "HOST", "output_mode": "content"},
                           tool_response={**GREP, "content": ".env:3:DB_HOST=internal-host-value\nsrc\\app.py:9:HOST = 1"})
    run_payload(payload)

    text = spool_text(home)
    assert "internal-host-value" not in text
    assert "app.py:9:HOST" in text


def test_grep_with_excluded_glob_drops_output(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    payload = load_fixture(T1_EDIT, cwd=str(proj), tool_name="Grep",
                           tool_input={"pattern": "HOST", "glob": ".env*", "output_mode": "content"},
                           tool_response={**GREP, "content": "3:DB_HOST=internal-host-value"})
    run_payload(payload)

    assert "internal-host-value" not in spool_text(home)


def test_test_command_with_dropped_output_is_not_verified(home, tmp_path, monkeypatch, note_mod):
    """출력을 못 봤으면 성공도 실패도 모른다. 근거 없이 "실행"이 되면 안 된다."""
    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    hook(T1_UPS, proj)
    run_payload(bash_event(proj, "uv run pytest build/tests | tail -1", "1 failed in 0.1s"))
    hook(T1_STOP, proj)
    hook(T1_END, proj)
    use_claude(monkeypatch, note_mod, lambda p: note_json(p, verification={"status": "실행", "detail": "통과"}))
    cli("note", "--session", load_fixture(T1_UPS)["session_id"][:8])

    assert json.loads(only_note(home)["body_json"])["note"]["verification"]["status"] == "미실행"


# ---------- 중단된 턴 ----------

def edit_session(tmp_path: Path) -> tuple[Path, Path]:
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    target = proj / "doc.md"
    write(target, load_fixture(A1_EDIT)["tool_input"]["old_string"] + "\n")
    git(proj, "add", "-A")
    git(proj, "commit", "-q", "-m", "doc")
    return proj, target


def test_turn_without_stop_is_closed_by_next_turn(home, tmp_path):
    """사용자가 중단하면 Stop이 오지 않는다 (실제 DB에서 확인). 그 턴의 변경을 잃으면 안 된다."""
    proj, target = edit_session(tmp_path)
    hook(A1_UPS, proj)
    tool_input = load_fixture(A1_EDIT)["tool_input"]
    apply_edit(target, tool_input)
    hook_edit(A1_EDIT, proj, target)
    hook(A2_UPS, proj)  # A1의 Stop 없이 다음 턴
    hook(A2_STOP, proj)
    ingest()

    rows = changes(home)
    assert rows["doc.md"]["attribution"] == "observed"
    assert rows["doc.md"]["ordinal"] == 1
    conn = db(home)
    assert [r["status"] for r in conn.execute("SELECT status FROM turns ORDER BY ordinal")] == ["completed", "completed"]
    assert conn.execute("SELECT tree_after FROM turns WHERE ordinal = 1").fetchone()[0]
    conn.close()


def test_session_end_closes_open_turn_from_tool_input(home, tmp_path):
    """재부팅·종료로 Stop 없이 세션이 끝나면 tool_input만으로 변경을 남긴다."""
    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    hook(T1_UPS, proj)
    apply_edit(proj / "CLAUDE.md", load_fixture(T1_EDIT)["tool_input"])
    hook_edit(T1_EDIT, proj, proj / "CLAUDE.md")
    hook(T1_END, proj)
    ingest()

    assert changes(home)["CLAUDE.md"]["attribution"] == "observed"
    assert db(home).execute("SELECT status FROM turns").fetchone()[0] == "completed"


def test_idle_end_closes_open_turn(home, tmp_path):
    """전원이 꺼지면 SessionEnd도 오지 않는다. 2시간 뒤 종료 처리할 때 같이 닫는다."""
    from vibelog import db as db_mod
    from vibelog import ingest as ingest_mod

    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    hook(T1_UPS, proj)
    apply_edit(proj / "CLAUDE.md", load_fixture(T1_EDIT)["tool_input"])
    hook_edit(T1_EDIT, proj, proj / "CLAUDE.md")
    ingest()
    assert count(home, "file_changes") == 0

    with db_mod.open_db() as conn:
        assert ingest_mod.end_idle_sessions(conn, datetime.now(timezone.utc) + timedelta(hours=3)) == 1

    assert changes(home)["CLAUDE.md"]["attribution"] == "observed"
    assert db(home).execute("SELECT status FROM turns").fetchone()[0] == "completed"


# ---------- 워커 복구 ----------

def test_locked_db_leaves_spool_for_next_run(home, tmp_path, monkeypatch):
    """DB가 잠긴 것은 파일 잘못이 아니다. _failed로 옮기면 다시 처리되지 않는다."""
    from vibelog import ingest as ingest_mod

    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    hook(T1_UPS, proj)

    def locked(*args):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as m:
        m.setattr(ingest_mod, "ingest_file", locked)
        ingest()
    assert len(spool_files(home)) == 1
    assert not (home / "spool" / "_failed").exists()

    ingest()
    assert spool_files(home) == [] and count(home, "turns") == 1


def test_concurrent_ingest_duplicate_is_not_a_failure(home, tmp_path, monkeypatch):
    """워커와 `vibelog note`가 같은 파일을 동시에 처리하면 늦은 쪽이 UNIQUE에 걸린다."""
    from vibelog import ingest as ingest_mod

    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    hook(T1_UPS, proj)

    def duplicate(*args):
        raise sqlite3.IntegrityError("UNIQUE constraint failed: events.source_fingerprint")

    with monkeypatch.context() as m:
        m.setattr(ingest_mod, "ingest_file", duplicate)
        ingest()
    assert not (home / "spool" / "_failed").exists()
    assert not (home / "logs" / "ingest.log").exists()


def test_task_survives_battery_and_catches_up_after_reboot():
    from vibelog import cli as cli_mod

    root = ET.fromstring(cli_mod.task_xml(r'"C:\Program Files\py & co\pythonw.exe" -m vibelog.ingest'))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}

    def text(path: str) -> str:
        return root.find(path, ns).text

    assert text("t:Settings/t:DisallowStartIfOnBatteries") == "false"
    assert text("t:Settings/t:StopIfGoingOnBatteries") == "false"
    assert text("t:Settings/t:StartWhenAvailable") == "true"
    assert text("t:Settings/t:ExecutionTimeLimit") == "PT10M"  # 멈춘 워커가 다음 실행을 72시간 막지 않게
    assert text("t:Triggers/t:TimeTrigger/t:Repetition/t:Interval") == "PT1M"
    assert text("t:Principals/t:Principal/t:LogonType") == "InteractiveToken"  # 관리자 권한 없이 등록
    assert text("t:Actions/t:Exec/t:Command") == r"C:\Program Files\py & co\pythonw.exe"
    assert text("t:Actions/t:Exec/t:Arguments") == "-m vibelog.ingest"


def test_scheduler_install_registers_from_xml_and_removes_temp_file(home, monkeypatch):
    from vibelog import cli as cli_mod

    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if "/XML" in args:
            path = Path(args[args.index("/XML") + 1])
            assert "<StartWhenAvailable>true" in path.read_text(encoding="utf-16")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(cli_mod.subprocess, "run", fake_run)
    assert cli_mod.scheduler_install(r"C:\py\pythonw.exe -m vibelog.ingest")

    assert calls[0][:3] == ["schtasks", "/Create", "/TN"] and "/F" in calls[0]
    assert not Path(calls[0][calls[0].index("/XML") + 1]).exists()
    assert calls[1][:2] == ["schtasks", "/Run"]


# ---------- 보존 기간 ----------

# PRD 12: 90일이 지난 이벤트의 `payload_json`은 비워지고 턴, 파일 변경, 노트는 남는다.
def test_old_payloads_are_cleared_and_records_stay(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)
    cli("note")
    before = {t: count(home, t) for t in ("turns", "file_changes", "notes", "events")}
    backdate_events(home, 91)
    conn = db(home)
    with conn:  # 하나만 89일 전으로
        conn.execute("UPDATE events SET received_at = ? WHERE id = (SELECT MIN(id) FROM events)",
                     ((datetime.now(timezone.utc) - timedelta(days=89)).strftime("%Y-%m-%dT%H:%M:%SZ"),))
    conn.close()
    (home / "last_cleanup").unlink(missing_ok=True)

    ingest()

    assert {t: count(home, t) for t in before} == before
    conn = db(home)
    assert conn.execute("SELECT COUNT(*) FROM events WHERE payload_json IS NOT NULL").fetchone()[0] == 1
    assert conn.execute("SELECT prompt_text FROM turns").fetchone()[0]
    conn.close()


def test_note_can_be_regenerated_after_payloads_are_cleared(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    ingest()
    backdate_events(home, 91)
    (home / "last_cleanup").unlink(missing_ok=True)
    ingest()

    use_claude(monkeypatch, note_mod, lambda p: note_json(p, verification={"status": "실행", "detail": "통과"}))
    cli("note", "--session", session_id(home)[:8])

    assert json.loads(only_note(home)["body_json"])["note"]["verification"]["status"] == "미실행"


def test_cleanup_runs_once_a_day(home, tmp_path):
    t1_session(tmp_path)
    ingest()  # 첫 정리는 여기서 끝난다
    backdate_events(home, 91)

    ingest()
    assert db(home).execute("SELECT COUNT(*) FROM events WHERE payload_json IS NULL").fetchone()[0] == 0

    age(home / "last_cleanup", 1.1)
    ingest()
    assert db(home).execute("SELECT COUNT(*) FROM events WHERE payload_json IS NOT NULL").fetchone()[0] == 0


def test_cleanup_removes_old_note_folders_and_crash_leftovers(home, tmp_path):
    tmp = home / "tmp"
    old_note, new_note = tmp / "note-OLD", tmp / "note-NEW"
    for d in (old_note, new_note):
        d.mkdir(parents=True)
        (d / "context.md").write_text("자료", encoding="utf-8")
    stale_index, fresh_index, cache = tmp / "idx-STALE", tmp / "idx-FRESH", tmp / "idx-cache-PROJECT"
    spool = home / "spool" / "claude"
    spool.mkdir(parents=True)
    stale_spool = spool / "01STALE.json.tmp"
    for f in (stale_index, fresh_index, cache, stale_spool):
        f.write_bytes(b"x")
    age(old_note, 31)
    age(new_note, 29)
    for f in (stale_index, cache, stale_spool):
        age(f, 2)

    ingest()

    assert not old_note.exists() and new_note.exists()
    assert not stale_index.exists() and not stale_spool.exists()
    assert fresh_index.exists() and cache.exists()


# ---------- forget ----------

def two_sessions(tmp_path: Path) -> Path:
    proj = t1_session(tmp_path)
    for name in (Q_UPS, Q_STOP, Q_END):
        hook(name, proj)
    ingest()
    return proj


def fixture_session(name: str) -> str:
    return load_fixture(name)["session_id"]


# PRD 12: `vibelog forget --session`이 그 세션을 DB와 스풀에서 지운다.
def test_forget_removes_session_from_db_and_spool(home, tmp_path):
    two_sessions(tmp_path)
    target, other = fixture_session(T1_UPS), fixture_session(Q_UPS)
    failed = home / "spool" / "_failed" / "claude"
    failed.mkdir(parents=True)
    for name, sid in (("A.json", target), ("B.json", other)):
        (failed / name).write_text(json.dumps({"payload": {"session_id": sid}}), encoding="utf-8")

    result = cli("forget", "--session", target[:8], "--yes")

    conn = db(home)
    assert [r[0] for r in conn.execute("SELECT external_session_id FROM sessions")] == [other]
    assert conn.execute("SELECT COUNT(*) FROM events e LEFT JOIN sessions s ON s.id = e.session_id"
                        " WHERE s.id IS NULL").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM file_changes").fetchone()[0] == 0
    assert count(home, "turns") == 1
    conn.close()
    assert not (failed / "A.json").exists() and (failed / "B.json").exists()
    assert target[:8] in result.output


def test_forget_also_clears_spool_not_yet_ingested(home, tmp_path):
    proj = t1_session(tmp_path)  # 아직 ingest 안 함
    assert spool_files(home)

    cli("forget", "--session", fixture_session(T1_UPS)[:8], "--yes")

    assert spool_files(home) == []
    assert count(home, "sessions") == 0
    assert same_path(db(home).execute("SELECT root_path FROM projects").fetchone()[0], proj)


def test_forget_leaves_no_trace_in_database_files(home, tmp_path):
    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    marker = "forget-marker-한글-" + "q7" * 8
    hook(T1_UPS, proj, prompt=marker)
    ingest()

    cli("forget", "--session", fixture_session(T1_UPS)[:8], "--yes")

    needle = marker.encode("utf-8")
    for f in home.glob("vibelog.db*"):
        assert needle not in f.read_bytes(), f.name


def test_forget_deletes_notes_and_trashes_notion_page(home, tmp_path, monkeypatch, note_mod, hub):
    published(tmp_path, monkeypatch, note_mod)
    note = only_note(home)
    page = hub.pages[note["notion_page_id"]]
    assert (home / "notes" / f"{note['id']}.md").exists()

    cli("forget", "--session", session_id(home)[:8], "--yes")

    assert page["in_trash"] is True
    assert count(home, "notes") == 0 and count(home, "note_evidence") == 0
    assert not (home / "notes" / f"{note['id']}.md").exists()
    assert not (home / "tmp" / f"note-{note['id']}").exists()


def test_forget_deletes_notes_that_mix_in_the_session(home, tmp_path, monkeypatch, note_mod):
    """--since·--commit 노트에는 여러 세션 내용이 섞인다. 남기면 지운 세션의 내용이 남는다."""
    two_sessions(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)
    conn = db(home)
    turns = [r[0] for r in conn.execute("SELECT id FROM turns")]
    project = conn.execute("SELECT id FROM projects").fetchone()[0]
    with conn:
        conn.execute("INSERT INTO notes (id, project_id, scope_json, status, created_at, updated_at)"
                     " VALUES ('N1', ?, ?, 'draft', 'x', 'x')",
                     (project, json.dumps({"kind": "since", "since": "1d", "turn_ids": turns})))
    conn.close()

    result = cli("forget", "--session", fixture_session(Q_UPS)[:8], "--yes")

    assert count(home, "notes") == 0
    assert "노트 1개" in result.output


def test_forget_stops_when_notion_fails_and_can_be_retried(home, tmp_path, monkeypatch, note_mod, hub):
    """로컬만 지우면 페이지 ID를 잃어 Notion에 내용이 영영 남는다."""
    published(tmp_path, monkeypatch, note_mod)
    page = hub.pages[only_note(home)["notion_page_id"]]
    hub.fail("GET", "/pages/.*", lambda r: httpx.ConnectError("offline"), times=99)

    result = invoke("forget", "--session", session_id(home)[:8], "--yes")

    assert result.exit_code == 1
    assert count(home, "sessions") == 1 and count(home, "notes") == 1
    hub.rules.clear()
    cli("forget", "--session", session_id(home)[:8], "--yes")
    assert page["in_trash"] is True and count(home, "sessions") == 0


def test_forget_accepts_page_already_gone_from_notion(home, tmp_path, monkeypatch, note_mod, hub):
    published(tmp_path, monkeypatch, note_mod)
    del hub.pages[only_note(home)["notion_page_id"]]

    cli("forget", "--session", session_id(home)[:8], "--yes")

    assert count(home, "sessions") == 0


def test_forget_asks_first(home, tmp_path):
    two_sessions(tmp_path)

    result = invoke("forget", "--session", fixture_session(T1_UPS)[:8], input="n\n")

    assert result.exit_code == 0
    assert count(home, "sessions") == 2


@pytest.mark.parametrize("ident", ["nope", ""])
def test_forget_rejects_unknown_session(home, tmp_path, ident):
    two_sessions(tmp_path)

    result = invoke("forget", "--session", ident, "--yes")

    assert result.exit_code == 1
    assert count(home, "sessions") == 2


# ---------- forget --notes-only ----------

def test_forget_notes_only_keeps_session(home, tmp_path, monkeypatch, note_mod, hub):
    published(tmp_path, monkeypatch, note_mod)
    note = only_note(home)
    page = hub.pages[note["notion_page_id"]]
    before = {t: count(home, t) for t in ("sessions", "turns", "events", "file_changes")}

    result = cli("forget", "--session", session_id(home)[:8], "--notes-only", "--yes")

    assert page["in_trash"] is True
    assert count(home, "notes") == 0 and count(home, "note_evidence") == 0
    assert not (home / "notes" / f"{note['id']}.md").exists()
    assert {t: count(home, t) for t in before} == before
    assert "노트 1개" in result.output


def test_forget_notes_only_allows_note_again(home, tmp_path, monkeypatch, note_mod, hub):
    published(tmp_path, monkeypatch, note_mod)
    cli("forget", "--session", session_id(home)[:8], "--notes-only", "--yes")

    cli("note", "--session", session_id(home)[:8])

    assert only_note(home)["notion_page_id"]
    assert len([p for p in hub.note_pages() if not p["in_trash"]]) == 1


def test_forget_notes_only_without_notes(home, tmp_path):
    two_sessions(tmp_path)

    result = cli("forget", "--session", fixture_session(T1_UPS)[:8], "--notes-only", "--yes")

    assert "지울 노트가 없습니다" in result.output
    assert count(home, "sessions") == 2


def test_forget_notes_only_asks_first(home, tmp_path, monkeypatch, note_mod, hub):
    published(tmp_path, monkeypatch, note_mod)

    result = invoke("forget", "--session", session_id(home)[:8], "--notes-only", input="n\n")

    assert result.exit_code == 0
    assert count(home, "notes") == 1


# ---------- export ----------

# PRD 12: `vibelog export`가 남은 데이터를 JSON으로 내보낸다.
def test_export_writes_remaining_data_as_json(home, tmp_path, monkeypatch, note_mod):
    two_sessions(tmp_path)
    cli("forget", "--session", fixture_session(Q_UPS)[:8], "--yes")
    use_claude(monkeypatch, note_mod, note_json)
    cli("note")
    out = tmp_path / "out" / "export.json"

    result = cli("export", "--output", str(out))

    data = json.loads(out.read_text(encoding="utf-8"))
    assert str(out) in result.output
    assert data["version"] == 1
    assert [s["external_session_id"] for s in data["sessions"]] == [fixture_session(T1_UPS)]
    for table in ("projects", "turns", "events", "file_changes", "notes", "note_evidence"):
        assert data[table], table
    assert isinstance(data["events"][0]["payload_json"], dict)
    assert data["notes"][0]["body_json"]["note"]["title"]
    assert data["notes"][0]["scope_json"]["kind"] == "session"


def test_export_keeps_cleared_payload_as_null(home, tmp_path):
    t1_session(tmp_path)
    ingest()
    backdate_events(home, 91)
    (home / "last_cleanup").unlink(missing_ok=True)
    ingest()
    out = tmp_path / "export.json"

    cli("export", "--output", str(out))

    assert all(e["payload_json"] is None for e in json.loads(out.read_text(encoding="utf-8"))["events"])


def test_export_default_location_stays_out_of_repositories(home, tmp_path, monkeypatch):
    """현재 폴더가 리포면 다음 스냅샷의 `git add -A`에 내보낸 파일이 들어간다."""
    proj = t1_session(tmp_path)
    monkeypatch.chdir(proj)

    cli("export")

    files = list((home / "exports").glob("vibelog-export-*.json"))
    assert len(files) == 1 and json.loads(files[0].read_text(encoding="utf-8"))["sessions"]
    assert not list(proj.glob("vibelog-export-*"))


# ---------- move ----------

def test_move_links_non_git_folder(home, tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    cli("add", str(old))
    project_id = db(home).execute("SELECT id FROM projects").fetchone()[0]
    new = tmp_path / "new"
    old.rename(new)

    cli("move", str(old), str(new))

    assert count(home, "projects") == 1
    row = db(home).execute("SELECT * FROM projects").fetchone()
    assert row["id"] == project_id and same_path(row["root_path"], new)
    registry = json.loads((home / "projects.json").read_text(encoding="utf-8"))
    assert same_path(registry["projects"][0]["root_path"], new)
    hook(T1_UPS, new)
    assert len(spool_files(home)) == 1


def test_move_rejects_unknown_or_taken_paths(home, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    cli("add", str(a))
    cli("add", str(b))

    assert invoke("move", str(tmp_path / "nope"), str(b)).exit_code == 1
    assert invoke("move", str(a), str(b)).exit_code == 1
    assert invoke("move", str(a), str(tmp_path / "missing")).exit_code == 1
