"""P1 인수 테스트: Codex CLI 수집 (PRD 5장 Codex 열, 11장 P1 완료 기준).

PRD 12장에는 Codex 전용 항목이 없어, 5장 Codex 열과 11장 완료 기준("Codex 세션이 같은 노트 흐름으로 나옴,
근거 수준 Correlated")에서 뽑았다.

테스트가 전제하는 구현 계약:
- Hook: `hook.py --provider codex` → `spool/codex/<ULID>.json`. ingest가 spool/codex도 처리한다.
- `turn_id` → turns.external_turn_id. Stop은 턴 완료, SessionEnd는 세션 종료 (안 오면 2시간 규칙).
- PostToolUse(Bash)의 종료 코드는 ingest가 `transcript_path` JSONL의 CommandExecution(id = tool_use_id)에서 읽어
  events.exit_code에 넣는다. transcript를 못 읽으면 NULL.
- 귀속: apply_patch의 패치(tool_input.command)로 바뀐 줄이 모두 설명되면 observed, 셸 명령으로 바뀐 파일은 correlated.
  스냅샷이 없으면 패치만으로 observed (Claude Edit과 같은 규칙).
- 노트: 종료 코드가 0이 아니면 실패. Codex 명령인데 종료 코드를 모르면 테스트 로그로 세지 않는다 (검증을 지어내지 않음).
  노트 머리말과 Notion Tool 속성은 "Codex".
- install-hooks: `~/.codex`가 있으면 `~/.codex/hooks.json`에 등록. 다른 Hook은 그대로, PowerShell에서 실행되는 형식.

입력은 `tests/fixtures/codex/`의 실제 Hook 샘플이다.
- 세션 01a1a574 (0.166.0, 2026-11-04): README 끝에 한 줄 추가(셸 명령) → python --version → 종료 코드 1
- 세션 01a1bebc (0.167.0, 2026-11-09): test_fail.py 생성 + pytest 실행(종료 코드 1) → python -c print('ok')(0)
- 세션 01a1becb (0.167.0, 2026-11-09 실사용): apply_patch로 tests/test_p1_codex.py 끝에 테스트 추가.
  UPS·apply_patch·Stop만 DB에 저장된 Hook 입력에서 꺼냈다 (파일명 시각은 초 단위까지만 실제 값)
transcript_path는 항상 tmp로 바꾼다 (실제 ~/.codex를 읽지 않는다).
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import FIXTURES, cli, db, ingest, load_fixture, make_repo, run_hook, session_fixtures, spool_files
from test_m3_note import note_json, use_claude

OLD = "01a1a574"   # M0 세션
NEW = "01a1bebc"   # 재수집 세션
TRANSCRIPT = FIXTURES / "codex" / "transcript_rollout_20261109T141625.jsonl"

OLD_UPS1 = "UserPromptSubmit_none_20261104T162757_973069.json"
OLD_READ = "PostToolUse_Bash_20261104T162802_959410.json"    # Get-Content README (출력이 cp949로 깨져 있음)
OLD_EDIT = "PostToolUse_Bash_20261104T162814_186554.json"    # README 끝에 한 줄 추가하는 PowerShell
OLD_STOP1 = "Stop_none_20261104T162816_540700.json"
OLD_END = "SessionEnd_none_20261104T162944_217635.json"

NEW_UPS1 = "UserPromptSubmit_none_20261109T141634_045740.json"
NEW_FAIL = "PostToolUse_Bash_20261109T141639_278604.json"    # Set-Content test_fail.py + python -m pytest (exit 1)
NEW_OK = "PostToolUse_Bash_20261109T141649_699512.json"      # python -c print('ok') (exit 0)
NEW_STOP2 = "Stop_none_20261109T141651_807136.json"

PATCH_UPS = "UserPromptSubmit_none_20261109T143356_000000.json"
PATCH = "PostToolUse_apply_patch_20261109T143424_000000.json"
PATCH_STOP = "Stop_none_20261109T143434_000000.json"
PATCH_FILE = "tests/test_p1_codex.py"
PATCH_ROOT = "C:/dev/workspace/VibeLog"  # 실사용 세션의 프로젝트 루트 (패치 안의 경로)


# ---------- 도우미 ----------

def codex_hook(name: str, proj: Path, transcript: Path | None = None, repeat: int = 1, **overrides) -> dict:
    """Codex fixture를 hook.py --provider codex로 실행한다. transcript가 없으면 존재하지 않는 tmp 경로를 넣는다."""
    payload = load_fixture(name, provider="codex", cwd=str(proj),
                           transcript_path=str(transcript or proj.parent / "no-transcript.jsonl"), **overrides)
    for _ in range(repeat):
        result = run_hook(payload, provider="codex")
        assert result.returncode == 0 and result.stdout == b"", name
    return payload


def run_session(prefix: str, proj: Path, transcript: Path | None = None, skip: tuple[str, ...] = (),
                before: dict | None = None, repeat: int = 1) -> None:
    """세션의 fixture를 수집 순서대로 실행한다. before[name]은 그 Hook 직전에 할 일(파일 변경 재현)."""
    for name in session_fixtures(prefix, provider="codex"):
        if name in skip:
            continue
        if before and name in before:
            before[name]()
        codex_hook(name, proj, transcript, repeat)


def copy_transcript(tmp_path: Path) -> Path:
    target = tmp_path / "codex-sessions" / "rollout.jsonl"
    target.parent.mkdir(parents=True)
    shutil.copy(TRANSCRIPT, target)
    return target


def create_test_fail(proj: Path):
    """NEW_FAIL 명령의 Set-Content가 한 일을 디스크에 재현한다."""
    return lambda: (proj / "test_fail.py").write_text("def test_x(): assert 1 == 2\n", encoding="utf-8")


def append_readme(proj: Path):
    """OLD_EDIT 명령이 한 일(README 끝에 한 줄 추가, OLD_STOP1의 답변 참고)을 디스크에 재현한다."""
    def run():
        readme = proj / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + "codex hook test\n", encoding="utf-8", newline="\n")
    return run


def codex_repo(tmp_path: Path) -> Path:
    proj = make_repo(tmp_path / "proj")
    (proj / "README.md").write_text("# VibeLog\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "-C", str(proj), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(proj), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-qm", "readme"], check=True, capture_output=True)
    cli("add", str(proj))
    return proj


# ---------- 수집·턴 조립 ----------

def test_codex_session_assembles_turns_by_turn_id_without_duplicates(home, tmp_path):
    proj = codex_repo(tmp_path)
    run_session(NEW, proj, copy_transcript(tmp_path), repeat=3)  # 같은 이벤트 3번 → 1건
    assert len(spool_files(home, "codex")) > 0
    ingest()
    assert spool_files(home, "codex") == []

    conn = db(home)
    [session] = conn.execute("SELECT * FROM sessions").fetchall()
    assert session["provider"] == "codex" and session["status"] == "ended"  # SessionEnd = 세션 종료
    turns = conn.execute("SELECT * FROM turns ORDER BY ordinal").fetchall()
    assert [t["external_turn_id"] for t in turns] == [load_fixture(NEW_UPS1, provider="codex")["turn_id"],
                                                      load_fixture(NEW_STOP2, provider="codex")["turn_id"]]
    assert all(t["status"] == "completed" for t in turns)  # Stop = 턴 완료
    assert "test_fail.py" in turns[0]["prompt_text"]
    assert turns[1]["assistant_text"] == load_fixture(NEW_STOP2, provider="codex")["last_assistant_message"]
    n_fixtures = len(session_fixtures(NEW, provider="codex"))
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == n_fixtures
    orphans = conn.execute("SELECT COUNT(*) FROM events WHERE turn_id IS NULL"
                           " AND event_name NOT IN ('SessionStart', 'SessionEnd')").fetchone()[0]
    assert orphans == 0


def test_codex_session_without_session_end_closes_after_two_hours(home, tmp_path):
    from vibelog import db as db_mod
    from vibelog import ingest as ingest_mod

    proj = codex_repo(tmp_path)
    run_session(OLD, proj, skip=(OLD_END,))
    ingest()
    conn = db_mod.connect()
    assert conn.execute("SELECT status FROM sessions").fetchone()[0] == "active"
    with conn:
        ingest_mod.end_idle_sessions(conn, now=datetime.now(timezone.utc) + timedelta(hours=3))
    assert conn.execute("SELECT status FROM sessions").fetchone()[0] == "ended"
    conn.close()


def test_mojibake_tool_response_is_spooled_and_ingested(home, tmp_path):
    """PowerShell 5.1 출력이 cp949로 깨진 tool_response도 Hook·ingest가 죽지 않고 그대로 남긴다."""
    proj = codex_repo(tmp_path)
    codex_hook(OLD_UPS1, proj)
    payload = codex_hook(OLD_READ, proj)
    assert "\ufffd" in payload["tool_response"] or "쨌" in payload["tool_response"]  # 실제로 깨진 샘플인지
    ingest()
    conn = db(home)
    row = conn.execute("SELECT payload_json FROM events WHERE event_name = 'PostToolUse'").fetchone()
    assert json.loads(row["payload_json"])["tool_response"].startswith("# VibeLog")
    assert not (home / "spool" / "_errors.log").exists()


def test_disabled_env_skips_codex_events(home, tmp_path):
    proj = codex_repo(tmp_path)
    payload = load_fixture(NEW_UPS1, provider="codex", cwd=str(proj))
    result = run_hook(payload, env_extra={"VIBELOG_DISABLE": "1"}, provider="codex")
    assert result.returncode == 0 and result.stdout == b""
    assert spool_files(home, "codex") == []


# ---------- 변경 귀속 ----------

def test_codex_shell_file_changes_are_correlated(home, tmp_path):
    proj = codex_repo(tmp_path)
    run_session(OLD, proj, before={OLD_EDIT: append_readme(proj)})
    ingest()
    conn = db(home)
    rows = conn.execute("SELECT path, change_type, attribution, patch FROM file_changes").fetchall()
    assert [(r["path"], r["change_type"], r["attribution"]) for r in rows] == [("README.md", "modified", "correlated")]
    assert "+codex hook test" in rows[0]["patch"]


def patch_lines(prefix: str) -> list[str]:
    """실제 apply_patch 패치에서 hunk 줄(prefix ' ' 문맥, '+' 추가)의 내용."""
    command = load_fixture(PATCH, provider="codex")["tool_input"]["command"]
    hunk = command.split("@@\n", 1)[1].split("*** End Patch")[0]
    return [line[1:] for line in hunk.splitlines() if line.startswith(prefix)]


def patch_turn(proj: Path, extra_line: str | None = None) -> None:
    """세션 01a1becb의 턴: 패치 전 파일(문맥 줄) → UPS → 패치 적용(+ extra_line) → apply_patch Hook → Stop."""
    target = proj / PATCH_FILE
    codex_hook(PATCH_UPS, proj)
    lines = patch_lines(" ") + patch_lines("+") + ([extra_line] if extra_line else [])
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    payload = load_fixture(PATCH, provider="codex")
    command = payload["tool_input"]["command"].replace(PATCH_ROOT, proj.as_posix())
    codex_hook(PATCH, proj, tool_input={"command": command})
    codex_hook(PATCH_STOP, proj)


def patch_repo(tmp_path: Path) -> Path:
    proj = codex_repo(tmp_path)
    (proj / "tests").mkdir()
    (proj / PATCH_FILE).write_text("\n".join(patch_lines(" ")) + "\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "-C", str(proj), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(proj), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-qm", "tests"], check=True, capture_output=True)
    return proj


def test_apply_patch_change_is_observed(home, tmp_path, monkeypatch):
    proj = patch_repo(tmp_path)
    patch_turn(proj)
    ingest()
    rows = db(home).execute("SELECT path, change_type, attribution FROM file_changes").fetchall()
    assert [tuple(r) for r in rows] == [(PATCH_FILE, "modified", "observed")]

    _, body, markdown = make_note(monkeypatch, home, "01a1becb")
    files = [r["desc"] for r in body["refs"].values() if r["type"] == "file_change"]
    assert len(files) == 1 and "AI가 수정" in files[0]
    assert "apply_patch" in markdown.split("## 내 메모")[0]  # 머리말이 근거 수준을 바르게 설명한다


def test_apply_patch_plus_unexplained_change_is_correlated(home, tmp_path):
    proj = patch_repo(tmp_path)
    patch_turn(proj, extra_line="# 패치에 없는 줄")
    ingest()
    rows = db(home).execute("SELECT path, attribution FROM file_changes").fetchall()
    assert [tuple(r) for r in rows] == [(PATCH_FILE, "correlated")]


def test_apply_patch_without_snapshot_is_observed_from_patch(home, tmp_path):
    proj = tmp_path / "plain"  # Git이 아닌 폴더: 스냅샷 없이 패치만 근거
    (proj / "tests").mkdir(parents=True)
    (proj / PATCH_FILE).write_text("\n".join(patch_lines(" ")) + "\n", encoding="utf-8")
    cli("add", str(proj))
    patch_turn(proj)
    ingest()
    [row] = db(home).execute("SELECT path, attribution, patch FROM file_changes").fetchall()
    assert (row["path"], row["attribution"]) == (PATCH_FILE, "observed")
    assert "+def test_command_exit_code_falls_back_to_status(tmp_path):" in row["patch"]


# ---------- 종료 코드 ----------

def exit_codes(home: Path) -> dict[str, int | None]:
    conn = db(home)
    rows = conn.execute("SELECT payload_json, exit_code FROM events WHERE event_name = 'PostToolUse'").fetchall()
    return {json.loads(r["payload_json"])["tool_use_id"]: r["exit_code"] for r in rows}


def test_exit_code_is_read_from_transcript(home, tmp_path):
    proj = codex_repo(tmp_path)
    run_session(NEW, proj, copy_transcript(tmp_path))
    ingest()
    assert exit_codes(home) == {load_fixture(NEW_FAIL, provider="codex")["tool_use_id"]: 1,
                                load_fixture(NEW_OK, provider="codex")["tool_use_id"]: 0}


def test_missing_transcript_leaves_exit_code_unknown(home, tmp_path):
    proj = codex_repo(tmp_path)
    run_session(NEW, proj)  # transcript_path가 없는 파일을 가리킨다
    ingest()
    assert set(exit_codes(home).values()) == {None}
    assert not (home / "spool" / "_failed").exists()


# ---------- 노트 ----------

def make_note(monkeypatch, home: Path, session_prefix: str) -> tuple[str, dict, str]:
    from vibelog import note as note_mod

    fake = use_claude(monkeypatch, note_mod, lambda prompt: note_json(prompt))
    cli("note", "--session", session_prefix)
    conn = db(home)
    row = conn.execute("SELECT * FROM notes").fetchone()
    markdown = (home / "notes" / f"{row['id']}.md").read_text(encoding="utf-8")
    return fake.calls[0]["prompt"], json.loads(row["body_json"]), markdown


def test_codex_session_note_uses_exit_code_for_verification(home, tmp_path, monkeypatch):
    proj = codex_repo(tmp_path)
    run_session(NEW, proj, copy_transcript(tmp_path), before={NEW_FAIL: create_test_fail(proj)})
    prompt, body, markdown = make_note(monkeypatch, home, NEW)

    assert "명령 · 테스트 · 실패" in prompt     # tool_response만 보면 실패인지 알 수 없다 (0.167.0)
    assert "Codex" in prompt.split("# 작업 자료", 1)[1]
    assert body["note"]["verification"]["status"] == "실패"
    assert "도구 Codex" in markdown and "도구 Claude" not in markdown
    files = [r["desc"] for r in body["refs"].values() if r["type"] == "file_change"]
    assert files and all("이 작업 중 변경" in d and "AI가 수정" not in d for d in files)  # 셸로 만든 파일


def test_codex_test_with_unknown_exit_code_is_not_counted_as_run(home, tmp_path, monkeypatch):
    proj = codex_repo(tmp_path)
    run_session(NEW, proj, before={NEW_FAIL: create_test_fail(proj)})  # transcript 없음
    prompt, body, _ = make_note(monkeypatch, home, NEW)

    assert "명령 · 테스트 · 성공" not in prompt
    assert body["note"]["verification"]["status"] == "미실행"


def test_notion_tool_property_follows_session_provider(home, tmp_path, monkeypatch):
    from vibelog import notion

    proj = codex_repo(tmp_path)
    run_session(NEW, proj, copy_transcript(tmp_path), before={NEW_FAIL: create_test_fail(proj)})
    make_note(monkeypatch, home, NEW)
    row = db(home).execute("SELECT * FROM notes").fetchone()
    assert notion._note_properties(row, "page")["Tool"] == {"select": {"name": "Codex"}}


# ---------- install-hooks ----------

HERDR = {"command": "powershell -NoProfile -File \"C:\\herdr.ps1\" session", "timeout": 10, "type": "command"}
CODEX_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd")


@pytest.fixture
def codex_home(tmp_path, monkeypatch, home):
    profile = tmp_path / "profile"
    (profile / ".claude").mkdir(parents=True)
    (profile / ".codex").mkdir()
    (profile / ".codex" / "hooks.json").write_text(
        json.dumps({"hooks": {"SessionStart": [{"hooks": [HERDR]}]}}), encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("HOME", str(profile))
    import vibelog.cli as cli_mod
    monkeypatch.setattr(cli_mod, "scheduler_install", lambda command: True)
    monkeypatch.setattr(cli_mod, "scheduler_remove", lambda: True)
    monkeypatch.setattr(cli_mod, "scheduler_status", lambda: "Ready")
    return SimpleNamespace(path=profile, hooks=profile / ".codex" / "hooks.json")


def codex_commands(path: Path, event: str) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [h for g in data.get("hooks", {}).get(event, []) for h in g["hooks"]
            if "vibelog/hook.py" in h["command"].replace("\\", "/")]


def test_install_registers_codex_hooks_and_keeps_others(codex_home):
    cli("install-hooks")
    cli("install-hooks")  # 두 번 실행해도 한 번만 등록

    for event in CODEX_EVENTS:
        [hook] = codex_commands(codex_home.hooks, event)
        assert not hook["command"].startswith('"')  # PowerShell 파서 오류 (PRD 5장 Codex 주의사항)
        assert shlex.split(hook["command"])[-2:] == ["--provider", "codex"]
        assert hook["timeout"] == (3 if event == "SessionEnd" else 5)
    data = json.loads(codex_hook_text := codex_home.hooks.read_text(encoding="utf-8"))
    assert HERDR in data["hooks"]["SessionStart"][0]["hooks"]
    assert (codex_home.path / ".codex" / "hooks.json.vibelog-backup").exists()
    assert "PostToolUseFailure" not in codex_hook_text  # Codex에는 없는 이벤트

    cli("install-hooks", "--uninstall")
    data = json.loads(codex_home.hooks.read_text(encoding="utf-8"))
    assert data == {"hooks": {"SessionStart": [{"hooks": [HERDR]}]}}


def test_installed_codex_command_runs_in_powershell(codex_home, tmp_path):
    """Codex는 Hook 명령을 PowerShell로 실행한다. 등록한 명령이 그대로 스풀에 쓰는지 본다."""
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    cli("install-hooks")
    [hook] = codex_commands(codex_home.hooks, "UserPromptSubmit")
    payload = json.dumps(load_fixture(NEW_UPS1, provider="codex", cwd=str(proj)), ensure_ascii=False).encode("utf-8")
    result = subprocess.run(["powershell", "-NoProfile", "-Command", hook["command"]],
                            input=payload, capture_output=True, shell=False, timeout=30)
    assert result.returncode == 0 and result.stdout == b"", result.stderr
    assert len(spool_files(codex_home.path.parent / "localappdata" / "VibeLog", "codex")) == 1


def test_codex_command_with_spaces_uses_call_operator():
    from vibelog.cli import codex_hook_command

    command = codex_hook_command(Path("C:/Program Files/Python/python.exe"), Path("C:/x/vibelog/hook.py"))
    assert command.startswith('& "C:/Program Files/Python/python.exe" ')
    assert command.endswith(" --provider codex")


def test_install_without_codex_folder_does_not_create_it(codex_home):
    shutil.rmtree(codex_home.path / ".codex")
    cli("install-hooks")
    assert not (codex_home.path / ".codex").exists()


def test_doctor_reports_codex_hooks(codex_home):
    cli("install-hooks")
    out = cli("doctor").output
    assert f"Codex Hook {len(CODEX_EVENTS)}/{len(CODEX_EVENTS)}" in out


def test_command_exit_code_falls_back_to_status(tmp_path):
    from vibelog.providers.codex import command_exit_code

    transcript = tmp_path / "status-only.jsonl"
    transcript.write_text(
        "\n".join(
            json.dumps({"payload": {"item": {
                "type": "CommandExecution", "id": status, "status": status,
            }}})
            for status in ("failed", "completed")
        ) + "\n",
        encoding="utf-8",
    )

    assert command_exit_code(str(transcript), "failed") == 1
    assert command_exit_code(str(transcript), "completed") == 0


def test_sessions_list_shows_tool(home, tmp_path):
    """`vibelog sessions`에서 Claude 세션과 Codex 세션을 구분할 수 있다."""
    from conftest import run_hooks

    proj = codex_repo(tmp_path)
    run_session(NEW, proj)
    run_hooks(["UserPromptSubmit_none_20261104T161231_446069.json"], proj)  # Claude 세션 284662ec
    ingest()
    output = cli("sessions").output
    [codex_line] = [l for l in output.splitlines() if f"  {NEW}  " in l]
    [claude_line] = [l for l in output.splitlines() if "  284662ec  " in l]
    assert "Codex " in codex_line and "Claude" not in codex_line  # SessionEnd로 종료
    assert "Claude*" in claude_line and "Codex" not in claude_line  # 질문만 하고 진행 중
