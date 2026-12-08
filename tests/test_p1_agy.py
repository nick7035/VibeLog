"""P1 인수 테스트: Antigravity CLI(agy) 수집 (PRD v1.11 5장 "Antigravity CLI", 12장 v1.11 항목).

테스트가 전제하는 구현 계약:
- Hook: `hook.py --provider agy` → `spool/agy/<ULID>.json`. hook.py가 agy 입력(camelCase)을 마스킹 전에 Claude 형식으로 바꾼다.
  conversationId → session_id, toolCall → tool_name/tool_input/tool_use_id, result → tool_response.
  edit_file → Edit(file_path, old_string, new_string), write_file → Write(file_path, content), run_command → Bash(command).
  `toolCall`, `result`, `lastUserInput` 키는 남기지 않는다.
- PreInvocation `invocationNum: 0` → UserPromptSubmit(prompt = lastUserInput, prompt_id = "step-<initialNumSteps>").
  invocationNum이 0이 아닌 PreInvocation은 스풀에 쓰지 않는다. PostToolUse의 `error`가 비어 있지 않으면 PostToolUseFailure.
- Stop: transcriptPath의 마지막 USER_INPUT 뒤 마지막 PLANNER_RESPONSE content → last_assistant_message.
- ingest: spool/agy를 처리. 턴 id가 없으므로 PostToolUse·Stop은 세션의 마지막 턴에 붙인다.
  Bash 종료 코드는 tool_response의 `Command exited with code N.`에서 읽고, 없으면 NULL.
- 귀속: Edit/Write와 같은 규칙 (tool_input으로 설명되면 observed, 명령으로 바뀐 파일은 correlated).
- 노트 머리말·Notion Tool 속성·`vibelog sessions`의 도구는 "Antigravity".
- install-hooks: `~/.gemini/antigravity-cli`가 있으면 `~/.gemini/config/hooks.json`에 이름 붙은 Hook "vibelog"
  (SessionStart, PreInvocation, PostToolUse(matcher "*"), Stop)를 넣는다. 다른 이름의 Hook은 그대로.

입력은 `tests/fixtures/agy/`의 실제 Hook 샘플이다 (agy 1.5.22, 2026-12-03, 대화 c8af74b2).
- 턴 1: "hello.py 파일을 새로 만들어서 '안녕'을 출력하게 하고, python hello.py로 실행해줘"
  → write_file hello.py(새 파일) → run_command `python hello.py` (code 0)
- 턴 2: "hello.py의 출력을 '안녕하세요'로 바꾸고, 그다음 python -c "import sys; sys.exit(3)"를 실행해서…"
  → edit_file hello.py → run_command (code 1)
샘플의 경로(테스트 리포)는 tmp 프로젝트 경로로, transcriptPath는 tmp 복사본으로 바꾼다 (실제 ~/.gemini를 읽지 않는다).
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import venv
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from conftest import FIXTURES, cli, db, ingest, make_repo, run_hook, spool_files
from test_m3_note import note_json, use_claude

AGY = FIXTURES / "agy"
SAMPLE_ROOT = (r"C:\Users\user\AppData\Local\Temp\claude\d513ab6c3eb0b1e4"
               r"\1e8debd6-e36a-4ea1-accd-df13c74d87fd\scratchpad\agy-sample")
TRANSCRIPT = AGY / "transcript_full_20261203T095126.jsonl"

WRITE = "PostToolUse_write_file_20261203T095132_296658.json"
RUN_OK = "PostToolUse_run_command_20261203T095139_441862.json"
EDIT = "PostToolUse_edit_file_20261203T095156_338199.json"
RUN_FAIL = "PostToolUse_run_command_20261203T095205_091775.json"
STOP2 = "Stop_none_20261203T095209_684663.json"

KST = timezone(timedelta(hours=9))
FIRST_PROMPT = "hello.py 파일을 새로 만들어서 '안녕'을 출력하게 하고, python hello.py로 실행해줘"


def fixtures() -> list[str]:
    """세션의 Hook 샘플, 수집 순서(파일명 시각)대로."""
    return sorted((p.name for p in AGY.glob("*.json")), key=lambda n: n.rsplit("_", 2)[-2:])


def raw(name: str) -> dict:
    return json.loads((AGY / name).read_text(encoding="utf-8"))


def _relocate(value, proj: Path):
    if isinstance(value, dict):
        return {k: _relocate(v, proj) for k, v in value.items()}
    if isinstance(value, list):
        return [_relocate(v, proj) for v in value]
    if isinstance(value, str):
        return value.replace(SAMPLE_ROOT, str(proj))
    return value


def agy_payload(name: str, proj: Path, transcript: Path | None = None) -> dict:
    payload = _relocate(raw(name), proj)
    payload["transcriptPath"] = str(transcript or proj.parent / "no-transcript.jsonl")
    return payload


def agy_hook(name: str, proj: Path, transcript: Path | None = None, repeat: int = 1, payload: dict | None = None):
    payload = payload or agy_payload(name, proj, transcript)
    for _ in range(repeat):
        result = run_hook(payload, provider="agy")
        assert result.returncode == 0 and result.stdout == b"", name
    return payload


def disk_effects(proj: Path) -> dict:
    """도구가 디스크에 한 일을 Hook 직전에 재현한다 (PostToolUse는 도구 실행 뒤에 온다)."""
    hello = proj / "hello.py"
    return {
        WRITE: lambda: hello.write_text("print('안녕')\n", encoding="utf-8", newline="\n"),
        EDIT: lambda: hello.write_text("print('안녕하세요')\n", encoding="utf-8", newline="\n"),
    }


def grow_transcript(transcript: Path, name: str) -> None:
    """실제 transcript처럼 그 Hook 시각까지 만들어진 단계만 남긴다 (파일명 시각은 KST, created_at은 UTC)."""
    stamp = datetime.strptime(name.rsplit("_", 2)[-2], "%Y%m%dT%H%M%S").replace(tzinfo=KST)
    lines = [line for line in TRANSCRIPT.read_text(encoding="utf-8").splitlines(keepends=True)
             if datetime.fromisoformat(json.loads(line)["created_at"].replace("Z", "+00:00")) <= stamp]
    transcript.write_text("".join(lines), encoding="utf-8")


def run_session(proj: Path, transcript: Path | None = None, repeat: int = 1, before: dict | None = None,
                override: dict | None = None) -> None:
    effects = {**disk_effects(proj), **(before or {})}
    for name in fixtures():
        if name in effects:
            effects[name]()
        if transcript:
            grow_transcript(transcript, name)
        payload = (override or {}).get(name)
        agy_hook(name, proj, transcript, repeat, payload)


def copy_transcript(tmp_path: Path) -> Path:
    """transcript 위치 (내용은 run_session이 Hook마다 그 시각까지로 채운다)."""
    target = tmp_path / "agy-brain" / "transcript_full.jsonl"
    target.parent.mkdir(parents=True)
    return target


def agy_repo(tmp_path: Path) -> Path:
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    return proj


def spooled(home: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8"))["payload"] for p in spool_files(home, "agy")]


# ---------- Hook: Claude 형식으로 바꿔 스풀 ----------

def test_hook_spools_agy_events_in_claude_shape(home, tmp_path):
    proj = agy_repo(tmp_path)
    run_session(proj, copy_transcript(tmp_path))
    payloads = spooled(home)

    names = [p["hook_event_name"] for p in payloads]
    assert names == ["SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUse", "Stop",
                     "UserPromptSubmit", "PostToolUse", "PostToolUse", "Stop"]  # 모델 호출마다 오는 PreInvocation은 버림
    assert {p["session_id"] for p in payloads} == {raw(STOP2)["conversationId"]}
    ups = [p for p in payloads if p["hook_event_name"] == "UserPromptSubmit"]
    assert ups[0]["prompt"] == FIRST_PROMPT
    assert [u["prompt_id"] for u in ups] == ["step-1", "step-7"]

    write, run_ok, edit, run_fail = [p for p in payloads if p["hook_event_name"] == "PostToolUse"]
    hello = str(proj / "hello.py")
    assert (write["tool_name"], write["tool_input"]) == ("Write", {"file_path": hello, "content": "print('안녕')\n"})
    assert edit["tool_name"] == "Edit"
    assert edit["tool_input"] == {"file_path": hello, "old_string": "print('안녕')", "new_string": "print('안녕하세요')"}
    assert run_fail["tool_name"] == "Bash" and run_fail["tool_input"]["command"] == 'python -c "import sys; sys.exit(3)"'
    assert "Command exited with code 1." in run_fail["tool_response"]
    assert edit["tool_use_id"] == raw(EDIT)["toolCall"]["id"]
    for p in payloads:
        assert not {"toolCall", "result", "lastUserInput"} & p.keys()


def test_stop_reads_last_answer_from_transcript(home, tmp_path):
    proj = agy_repo(tmp_path)
    run_session(proj, copy_transcript(tmp_path))
    stops = [p for p in spooled(home) if p["hook_event_name"] == "Stop"]
    assert stops[0]["last_assistant_message"].endswith("실행 결과:\n```\n안녕\n```")
    assert "종료 코드 `1`로 실패함을 확인했습니다" in stops[1]["last_assistant_message"]


def test_stop_without_transcript_still_spools(home, tmp_path):
    proj = agy_repo(tmp_path)
    agy_hook(STOP2, proj)  # transcriptPath가 없는 파일
    [stop] = spooled(home)
    assert stop["hook_event_name"] == "Stop" and "last_assistant_message" not in stop
    assert not (home / "spool" / "_errors.log").exists()


def test_failed_tool_becomes_post_tool_use_failure(home, tmp_path):
    proj = agy_repo(tmp_path)
    payload = agy_payload(EDIT, proj)
    payload["error"] = "target content not found"
    agy_hook(EDIT, proj, payload=payload)
    [event] = spooled(home)
    assert event["hook_event_name"] == "PostToolUseFailure" and event["error"] == "target content not found"


def test_excluded_file_content_is_not_spooled(home, tmp_path):
    proj = agy_repo(tmp_path)
    payload = agy_payload(EDIT, proj)
    payload["toolCall"]["args"].update(Path=str(proj / ".env"), Target="API=old-value", Replacement="API=new-value")
    agy_hook(EDIT, proj, payload=payload)
    text = spool_files(home, "agy")[0].read_text(encoding="utf-8")
    assert "old-value" not in text and "new-value" not in text


def test_disabled_env_and_unregistered_folder_skip_agy_events(home, tmp_path):
    proj = agy_repo(tmp_path)
    result = run_hook(agy_payload(WRITE, proj), env_extra={"VIBELOG_DISABLE": "1"}, provider="agy")
    assert result.returncode == 0 and result.stdout == b""
    other = make_repo(tmp_path / "other")
    agy_hook(WRITE, other)
    assert spool_files(home, "agy") == []


# ---------- ingest: 세션·턴 ----------

def test_agy_session_assembles_turns_without_duplicates(home, tmp_path):
    proj = agy_repo(tmp_path)
    run_session(proj, copy_transcript(tmp_path), repeat=3)  # 같은 이벤트 3번 → 1건
    ingest()
    assert spool_files(home, "agy") == []

    conn = db(home)
    [session] = conn.execute("SELECT * FROM sessions").fetchall()
    assert session["provider"] == "agy" and session["external_session_id"] == raw(STOP2)["conversationId"]
    turns = conn.execute("SELECT * FROM turns ORDER BY ordinal").fetchall()
    assert [t["prompt_text"] for t in turns] == [FIRST_PROMPT, raw(STOP2)["lastUserInput"]]
    assert all(t["status"] == "completed" for t in turns)
    assert "종료 코드 `1`로 실패함" in turns[1]["assistant_text"]
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 9
    per_turn = conn.execute("SELECT t.ordinal, COUNT(*) FROM events e JOIN turns t ON t.id = e.turn_id"
                            " GROUP BY t.ordinal ORDER BY t.ordinal").fetchall()
    assert [tuple(r) for r in per_turn] == [(1, 4), (2, 4)]  # UPS, 도구 2개, Stop
    assert conn.execute("SELECT COUNT(*) FROM events WHERE turn_id IS NULL"
                        " AND event_name != 'SessionStart'").fetchone()[0] == 0


def test_exit_code_is_read_from_result(home, tmp_path):
    proj = agy_repo(tmp_path)
    background = agy_payload(RUN_OK, proj)
    background["result"] = "Command is running in the background. Command ID: 123"
    run_session(proj, override={RUN_OK: background})
    ingest()
    rows = db(home).execute("SELECT payload_json, exit_code FROM events WHERE tool_name = 'Bash'").fetchall()
    codes = {json.loads(r["payload_json"])["tool_use_id"]: r["exit_code"] for r in rows}
    assert codes == {raw(RUN_OK)["toolCall"]["id"]: None, raw(RUN_FAIL)["toolCall"]["id"]: 1}


# ---------- 변경 귀속 ----------

def test_edit_and_write_are_observed(home, tmp_path):
    proj = agy_repo(tmp_path)
    run_session(proj, copy_transcript(tmp_path))
    ingest()
    rows = db(home).execute("SELECT t.ordinal, f.path, f.change_type, f.attribution FROM file_changes f"
                            " JOIN turns t ON t.id = f.turn_id ORDER BY t.ordinal").fetchall()
    assert [tuple(r) for r in rows] == [(1, "hello.py", "added", "observed"), (2, "hello.py", "modified", "observed")]


def test_file_changed_by_command_is_correlated(home, tmp_path):
    proj = agy_repo(tmp_path)
    run_session(proj, before={RUN_OK: lambda: (proj / "out.txt").write_text("made by command\n", encoding="utf-8")})
    ingest()
    rows = db(home).execute("SELECT path, attribution FROM file_changes WHERE path = 'out.txt'").fetchall()
    assert [tuple(r) for r in rows] == [("out.txt", "correlated")]


# ---------- 노트·Notion ----------

def make_note(monkeypatch, home: Path) -> tuple[str, dict, str]:
    from vibelog import note as note_mod

    fake = use_claude(monkeypatch, note_mod, lambda prompt: note_json(prompt))
    cli("note", "--session", raw(STOP2)["conversationId"][:8])
    row = db(home).execute("SELECT * FROM notes").fetchone()
    markdown = (home / "notes" / f"{row['id']}.md").read_text(encoding="utf-8")
    return fake.calls[0]["prompt"], json.loads(row["body_json"]), markdown


def test_agy_session_note_says_antigravity(home, tmp_path, monkeypatch):
    from vibelog import notion

    proj = agy_repo(tmp_path)
    run_session(proj, copy_transcript(tmp_path))
    prompt, body, markdown = make_note(monkeypatch, home)

    material = prompt.split("# 작업 자료", 1)[1]
    assert "Antigravity" in material
    assert "명령 · 실패" in material and "명령 · 성공" in material
    assert "도구 Antigravity" in markdown
    files = [r["desc"] for r in body["refs"].values() if r["type"] == "file_change"]
    assert files and all("AI가 수정" in d for d in files)
    row = db(home).execute("SELECT * FROM notes").fetchone()
    assert notion._note_properties(row, "page")["Tool"] == {"select": {"name": "Antigravity"}}


def test_agy_test_with_unknown_exit_code_is_not_counted_as_run(home, tmp_path, monkeypatch):
    proj = agy_repo(tmp_path)
    test_run = agy_payload(RUN_OK, proj)
    test_run["toolCall"]["args"]["CommandLine"] = "python -m pytest"
    test_run["result"] = "Command is running in the background. Command ID: 123"
    run_session(proj, copy_transcript(tmp_path), override={RUN_OK: test_run})
    prompt, body, _ = make_note(monkeypatch, home)
    assert "명령 · 테스트 · 성공" not in prompt
    assert body["note"]["verification"]["status"] == "미실행"


def test_sessions_list_shows_antigravity(home, tmp_path):
    proj = agy_repo(tmp_path)
    run_session(proj, copy_transcript(tmp_path))
    ingest()
    out = cli("sessions").output
    assert raw(STOP2)["conversationId"][:8] in out and "Antigravity" in out


# ---------- install-hooks ----------

HERDR = {"command": "powershell -NoProfile -EncodedCommand AAAA", "timeout": 10, "type": "command"}
AGY_EVENTS = ("SessionStart", "PreInvocation", "PostToolUse", "Stop")


@pytest.fixture
def agy_home(tmp_path, monkeypatch, home):
    profile = tmp_path / "profile"
    (profile / ".claude").mkdir(parents=True)
    (profile / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (profile / ".gemini" / "config").mkdir()
    hooks = profile / ".gemini" / "config" / "hooks.json"
    hooks.write_text(json.dumps({"herdr": {"PreInvocation": [HERDR]}}), encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("HOME", str(profile))
    import vibelog.cli as cli_mod
    monkeypatch.setattr(cli_mod, "scheduler_install", lambda command: True)
    monkeypatch.setattr(cli_mod, "scheduler_remove", lambda: True)
    monkeypatch.setattr(cli_mod, "scheduler_status", lambda: "Ready")
    return SimpleNamespace(path=profile, hooks=hooks)


def agy_handlers(spec: dict, event: str) -> list[dict]:
    entries = spec.get(event, [])
    return [h for e in entries for h in (e["hooks"] if "matcher" in e else [e])]


def test_install_registers_agy_hooks_and_keeps_others(agy_home):
    cli("install-hooks")
    cli("install-hooks")  # 두 번 실행해도 한 번만 등록

    data = json.loads(agy_home.hooks.read_text(encoding="utf-8"))
    assert data["herdr"] == {"PreInvocation": [HERDR]}
    spec = data["vibelog"]
    assert set(spec) == set(AGY_EVENTS)
    assert spec["PostToolUse"][0]["matcher"] == "*"
    for event in AGY_EVENTS:
        [hook] = agy_handlers(spec, event)
        assert hook["type"] == "command" and hook["timeout"] == 5
        assert shlex.split(hook["command"])[-2:] == ["--provider", "agy"]
        assert "vibelog/hook.py" in hook["command"].replace("\\", "/")
    assert agy_home.hooks.with_name("hooks.json.vibelog-backup").exists()

    cli("install-hooks", "--uninstall")
    assert json.loads(agy_home.hooks.read_text(encoding="utf-8")) == {"herdr": {"PreInvocation": [HERDR]}}


def test_install_creates_agy_hooks_file_when_missing(agy_home):
    agy_home.hooks.unlink()
    cli("install-hooks")
    assert set(json.loads(agy_home.hooks.read_text(encoding="utf-8"))) == {"vibelog"}


def test_install_without_agy_folder_does_not_create_it(agy_home):
    shutil.rmtree(agy_home.path / ".gemini")
    cli("install-hooks")
    assert not (agy_home.path / ".gemini").exists()


def run_like_agy(command: str, payload: dict) -> subprocess.CompletedProcess:
    """agy는 명령 전체를 따옴표로 감싸고 안쪽 `"`를 `\\"`로 바꿔 `cmd /c`에 넘긴다 (agy 1.5.25 로그의 오류로 확인)."""
    escaped = command.replace('"', '\\"')
    return subprocess.run(f'cmd /c "{escaped}"', input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                          capture_output=True, shell=False, timeout=30)


def test_installed_agy_command_runs_in_cmd(agy_home, tmp_path):
    """등록한 명령을 agy처럼 실행하면 그대로 스풀에 쓰는지 본다."""
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    cli("install-hooks")
    [hook] = agy_handlers(json.loads(agy_home.hooks.read_text(encoding="utf-8"))["vibelog"], "PostToolUse")
    result = run_like_agy(hook["command"], agy_payload(WRITE, proj))
    assert result.returncode == 0 and result.stdout == b"", result.stderr
    assert len(spool_files(agy_home.path.parent / "localappdata" / "VibeLog", "agy")) == 1


def test_doctor_reports_agy_hooks(agy_home):
    cli("install-hooks")
    assert f"Antigravity Hook {len(AGY_EVENTS)}/{len(AGY_EVENTS)}" in cli("doctor").output


@pytest.mark.parametrize("script_dir", ["src", "my src"])
def test_agy_command_with_spaces_runs(agy_home, tmp_path, script_dir):
    """사용자 이름에 공백이 있으면 Python 경로에도 공백이 있다. 따옴표는 agy가 깨뜨리므로 쓰지 않는다."""
    from vibelog.cli import agy_hook_command, hook_script

    root = tmp_path / "LEE ji wook"
    venv.create(root / "tool" / "venv", with_pip=False)
    script = root / script_dir / "vibelog" / "hook.py"
    shutil.copytree(hook_script().parent, script.parent)
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    if script_dir == "my src":  # Python 폴더에서 본 상대 경로에도 공백이 남으면 만들 수 없다
        with pytest.raises(ValueError):
            agy_hook_command(root / "tool" / "venv" / "Scripts" / "python.exe", script)
        return
    command = agy_hook_command(root / "tool" / "venv" / "Scripts" / "python.exe", script)
    assert '"' not in command
    result = run_like_agy(command, agy_payload(WRITE, proj))
    assert result.returncode == 0 and result.stdout == b"", result.stderr
    assert len(spool_files(agy_home.path.parent / "localappdata" / "VibeLog", "agy")) == 1


def test_agy_command_without_spaces_is_plain():
    from vibelog.cli import agy_hook_command

    assert agy_hook_command(Path("C:/py/python.exe"), Path("C:/x/hook.py")) == "C:/py/python.exe C:/x/hook.py --provider agy"


def test_install_stops_before_writing_when_agy_command_is_impossible(agy_home, monkeypatch):
    import vibelog.cli as cli_mod

    def impossible():
        raise ValueError("공백")

    monkeypatch.setattr(cli_mod, "agy_hook_command", impossible)
    before = agy_home.hooks.read_bytes()
    assert CliRunner().invoke(cli_mod.app, ["install-hooks"]).exit_code != 0
    assert agy_home.hooks.read_bytes() == before and not (agy_home.path / ".claude" / "settings.json").exists()


def set_agy_command(agy_home, command: str) -> None:
    data = json.loads(agy_home.hooks.read_text(encoding="utf-8"))
    for event in AGY_EVENTS:
        for hook in agy_handlers(data["vibelog"], event):
            hook["command"] = command
    agy_home.hooks.write_text(json.dumps(data), encoding="utf-8")


def test_doctor_checks_files_of_agy_command_with_spaces(agy_home, tmp_path):
    from vibelog.cli import agy_hook_command, hook_script

    python = tmp_path / "LEE ji wook" / "python.exe"
    python.parent.mkdir()
    python.touch()
    cli("install-hooks")
    set_agy_command(agy_home, agy_hook_command(python, hook_script()))
    assert "파일이 없습니다" not in cli("doctor").output
    python.unlink()
    assert f"파일이 없습니다: {python}" in cli("doctor").output


def test_doctor_reports_old_quoted_agy_command(agy_home):
    """예전 형식은 등록돼 있어도 agy에서 실행되지 않는다."""
    cli("install-hooks")
    set_agy_command(agy_home, '""C:/Users/LEE ji wook/python.exe" E:/dev/VibeLog/src/vibelog/hook.py --provider agy"')
    out = cli("doctor").output
    assert f"[!!] Antigravity Hook 0/{len(AGY_EVENTS)}" in out and "install-hooks" in out
