"""M1 보조 테스트: install-hooks, doctor. (PRD 12장에 해당 항목 없음)

실제 ~/.claude/settings.json과 작업 스케줄러는 건드리지 않는다:
USERPROFILE을 tmp로 바꾸고, 스케줄러 호출(vibelog.cli.scheduler_*)은 가짜로 바꾼다.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from conftest import cli, load_fixture, make_repo, spool_files

UPS = "UserPromptSubmit_none_20261104T161231_446069.json"
EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd")


@pytest.fixture
def user_home(tmp_path, monkeypatch, home):
    profile = tmp_path / "profile"
    (profile / ".claude").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("HOME", str(profile))
    calls = []
    import vibelog.cli as cli_mod
    monkeypatch.setattr(cli_mod, "scheduler_install", lambda command: calls.append(("install", command)) or True)
    monkeypatch.setattr(cli_mod, "scheduler_remove", lambda: calls.append(("remove",)) or True)
    monkeypatch.setattr(cli_mod, "scheduler_status", lambda: "Ready")
    return SimpleNamespace(path=profile, calls=calls)


def settings(profile):
    return json.loads((profile / ".claude" / "settings.json").read_text(encoding="utf-8"))


def vibelog_commands(data, event):
    return [h["command"] for group in data.get("hooks", {}).get(event, []) for h in group["hooks"]
            if "vibelog/hook.py" in h["command"].replace("\\", "/")]


def test_install_registers_all_events_with_absolute_paths(user_home):
    cli("install-hooks")

    data = settings(user_home.path)
    for event in EVENTS:
        [command] = vibelog_commands(data, event)
        python, hook, *rest = shlex.split(command)
        assert rest == ["--provider", "claude"]
        assert python.endswith("python.exe") and ":" in python  # 절대 경로
        assert hook.endswith("src/vibelog/hook.py") and ":" in hook
    groups = data["hooks"]["PostToolUse"]
    assert groups[0]["hooks"][0]["timeout"] == 5
    assert user_home.calls[0][0] == "install"
    assert user_home.calls[0][1].endswith("-m vibelog.ingest")


def test_installed_command_actually_spools(user_home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    cli("install-hooks")
    [command] = vibelog_commands(settings(user_home.path), "UserPromptSubmit")

    payload = json.dumps(load_fixture(UPS, cwd=str(proj)), ensure_ascii=False).encode("utf-8")
    result = subprocess.run(shlex.split(command), input=payload, capture_output=True, shell=False)

    assert result.returncode == 0 and result.stdout == b""
    assert len(spool_files(user_home.path.parent / "localappdata" / "VibeLog")) == 1


def test_install_preserves_other_settings_and_is_idempotent(user_home):
    other = {"type": "command", "command": "echo mine"}
    path = user_home.path / ".claude" / "settings.json"
    path.write_text(json.dumps({
        "model": "opus",
        "hooks": {"Stop": [{"hooks": [other]}], "PreToolUse": [{"matcher": "Bash", "hooks": [other]}]},
    }), encoding="utf-8")

    cli("install-hooks")
    cli("install-hooks")

    data = settings(user_home.path)
    assert data["model"] == "opus"
    assert data["hooks"]["PreToolUse"] == [{"matcher": "Bash", "hooks": [other]}]
    assert other in [h for g in data["hooks"]["Stop"] for h in g["hooks"]]
    for event in EVENTS:
        assert len(vibelog_commands(data, event)) == 1


def test_install_refuses_broken_settings(user_home):
    path = user_home.path / ".claude" / "settings.json"
    path.write_text("{ not json", encoding="utf-8")

    result = CliRunner().invoke(__import__("vibelog.cli", fromlist=["app"]).app, ["install-hooks"])

    assert result.exit_code != 0
    assert path.read_text(encoding="utf-8") == "{ not json"


def test_uninstall_removes_only_vibelog(user_home):
    other = {"type": "command", "command": "echo mine"}
    (user_home.path / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [other]}]}}), encoding="utf-8")
    cli("install-hooks")

    cli("install-hooks", "--uninstall")

    data = settings(user_home.path)
    assert data["hooks"] == {"Stop": [{"hooks": [other]}]}
    assert ("remove",) in user_home.calls


def test_doctor_reports_state(user_home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    stranger = make_repo(tmp_path / "stranger")
    cli("add", str(proj))
    cli("install-hooks")
    from conftest import run_hook
    run_hook(load_fixture(UPS, cwd=str(proj)))
    run_hook(load_fixture(UPS, cwd=str(stranger)))
    run_hook(b"{broken")

    out = cli("doctor").output

    assert "Hook" in out and "6/6" in out
    assert "Ready" in out
    assert "스풀 대기: 1" in out
    assert str(stranger) in out          # 최근 버려진 이벤트가 있는 미등록 폴더
    assert "JSONDecodeError" in out      # 마지막 Hook 오류
    assert "proj" in out


def test_doctor_without_install(user_home):
    out = cli("doctor").output
    assert "0/6" in out


def _set_vibelog_command(profile, command):
    path = profile / ".claude" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for groups in data["hooks"].values():
        for group in groups:
            for h in group["hooks"]:
                h["command"] = command
    path.write_text(json.dumps(data), encoding="utf-8")


def test_doctor_accepts_hook_from_other_working_python(user_home, tmp_path):
    """전역 설치(uv tool)의 doctor가 저장소 .venv Python으로 등록된 Hook을 문제로 보지 않는다."""
    cli("install-hooks")
    other_python = tmp_path / "other" / "python.exe"
    other_python.parent.mkdir()
    other_python.write_bytes(b"")
    from vibelog.cli import hook_script
    _set_vibelog_command(user_home.path, f"{other_python.as_posix()} {hook_script().as_posix()} --provider claude")

    out = cli("doctor").output

    assert "Hook 명령" not in out


def test_doctor_flags_hook_with_missing_python(user_home, tmp_path):
    cli("install-hooks")
    from vibelog.cli import hook_script
    _set_vibelog_command(user_home.path, f"{(tmp_path / 'gone' / 'python.exe').as_posix()} "
                                         f"{hook_script().as_posix()} --provider claude")

    out = cli("doctor").output

    assert "[!!] Hook 명령" in out and "gone" in out


def test_doctor_reports_events_without_turn(user_home, tmp_path):
    """턴에 붙지 못한 이벤트(SessionStart·SessionEnd 제외)가 있으면 doctor가 건수와 세션을 알린다."""
    from conftest import ingest, run_hook
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    # 같은 세션의 UserPromptSubmit 없이 PostToolUse만 오면 붙을 턴이 없다
    tool = load_fixture("PostToolUse_Bash_20261105T085030_525000.json", cwd=str(proj))
    run_hook(tool)
    run_hook(load_fixture("SessionStart_none_20261104T160129_902546.json", cwd=str(proj)))
    ingest()

    out = cli("doctor").output

    assert "[!!] 턴에 연결되지 않은 이벤트: 1건" in out
    assert tool["session_id"][:8] in out


def test_doctor_ok_when_all_events_in_turns(user_home, tmp_path):
    from conftest import ingest, run_hooks, session_fixtures
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    run_hooks(session_fixtures("9625fe24", start="20261105T085023", end="20261105T085312_999999"), cwd=proj)
    ingest()

    out = cli("doctor").output

    assert "[OK] 턴에 연결되지 않은 이벤트: 0건" in out
