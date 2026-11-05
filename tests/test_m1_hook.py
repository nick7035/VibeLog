"""M1 인수 테스트: hook.py (PRD 12장 중 Hook·수집 범위 항목)."""

from __future__ import annotations

import ast
import sqlite3
import statistics
import sys
import time

from conftest import HOOK, cli, load_fixture, make_repo, run_hook, spool_files

UPS = "UserPromptSubmit_none_20261104T161231_446069.json"
EDIT = "PostToolUse_Edit_20261104T160342_682329.json"


# PRD 12: Hook 스크립트가 예외를 던져도(DB 잠김, 디스크 쓰기 실패) exit 0이고 stdout이 비어 있다.

def test_hook_db_locked_still_exit0_and_spools(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))

    lock = sqlite3.connect(home / "vibelog.db", timeout=0)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        result = run_hook(load_fixture(UPS, cwd=str(proj)))
    finally:
        lock.rollback()
        lock.close()

    assert result.returncode == 0
    assert result.stdout == b""
    # Hook은 DB를 쓰지 않으므로 잠겨 있어도 스풀에는 남는다
    assert len(spool_files(home)) == 1


def test_hook_spool_write_failure_exit0_and_logs_error(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    # spool/claude 자리에 파일을 두어 디렉터리 생성·쓰기를 실패시킨다
    (home / "spool").mkdir(parents=True, exist_ok=True)
    (home / "spool" / "claude").write_text("not a directory", encoding="utf-8")

    result = run_hook(load_fixture(UPS, cwd=str(proj)))

    assert result.returncode == 0
    assert result.stdout == b""
    errors = home / "spool" / "_errors.log"
    assert errors.is_file() and errors.read_text(encoding="utf-8").strip()


def test_hook_garbage_stdin_exit0_no_stdout(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))

    for raw in (b"", b"{not json", b"\xff\xfe\x00broken", b"[1, 2, 3]"):
        result = run_hook(raw)
        assert result.returncode == 0, raw
        assert result.stdout == b"", raw


# PRD 12: Hook 실행 시간이 fixture 리포(파일 500개)에서 300ms 이내다.
# UPS는 Git 스냅샷까지 포함한다(M2). 첫 실행은 임시 인덱스 캐시를 만드는 실행이라 제외한다.

def test_hook_runs_under_300ms_on_500_file_repo(home, tmp_path):
    proj = make_repo(tmp_path / "proj", n_files=500)
    cli("add", str(proj))
    payload = load_fixture(UPS, cwd=str(proj))

    run_hook(payload)  # 첫 실행(.pyc 생성 등)은 제외
    times = []
    for _ in range(5):
        t0 = time.perf_counter()
        result = run_hook(payload)
        times.append(time.perf_counter() - t0)
        assert result.returncode == 0

    assert statistics.median(times) < 0.300, times


# PRD 12: VIBELOG_DISABLE=1로 실행한 claude -p 세션은 수집되지 않는다. (Hook 쪽 동작)

def test_hook_disabled_by_env_collects_nothing(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))

    for name in (UPS, EDIT):
        result = run_hook(load_fixture(name, cwd=str(proj)), env_extra={"VIBELOG_DISABLE": "1"})
        assert result.returncode == 0
        assert result.stdout == b""

    assert spool_files(home) == []


# PRD 12: 일시정지한 프로젝트와 미등록 폴더의 이벤트는 스풀에 쌓이지 않는다.

def test_unregistered_folder_not_spooled(home, tmp_path):
    registered = make_repo(tmp_path / "registered")
    stranger = make_repo(tmp_path / "stranger")
    cli("add", str(registered))

    result = run_hook(load_fixture(UPS, cwd=str(stranger)))

    assert result.returncode == 0 and result.stdout == b""
    assert spool_files(home) == []


def test_registered_project_and_subfolder_are_spooled(home, tmp_path):
    """대조군: 등록 프로젝트(하위 폴더 포함)는 수집된다. 이게 없으면 위 테스트가 공허해진다."""
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))

    run_hook(load_fixture(UPS, cwd=str(proj)))
    run_hook(load_fixture(UPS, cwd=str(proj / "pkg0")))

    assert len(spool_files(home)) == 2


def test_paused_project_not_spooled(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    cli("pause", str(proj))

    result = run_hook(load_fixture(UPS, cwd=str(proj)))

    assert result.returncode == 0 and result.stdout == b""
    assert spool_files(home) == []


# PRD 12: `.env` 내용과 토큰 패턴이 ... 없다.  ← M1은 Hook(저장 전) 마스킹 단계만 확인한다.
# 프롬프트 파일·Notion 쪽은 M3·M4에서 같은 항목으로 다시 확인한다.

FAKE_ANTHROPIC = "sk-ant-api03-" + "Q7xL2mP9vR4kT8nW1zY6bC3d" * 2
FAKE_GITHUB = "ghp_" + "aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bC1dE3fG5"
FAKE_PASSWORD = "hunter2-very-secret"


def test_spool_masks_token_patterns(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    prompt = f"키는 {FAKE_ANTHROPIC} 이고 깃허브는 {FAKE_GITHUB}, 그리고 password={FAKE_PASSWORD} 야"

    run_hook(load_fixture(UPS, cwd=str(proj), prompt=prompt))

    [spooled] = spool_files(home)
    text = spooled.read_text(encoding="utf-8")
    for secret in (FAKE_ANTHROPIC, FAKE_GITHUB, FAKE_PASSWORD):
        assert secret not in text
    assert "[REDACTED]" in text


def test_spool_never_contains_env_file_content(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    env_path = str(proj / ".env")
    old, new = "API_TOKEN=old-plain-value-1234", "API_TOKEN=new-plain-value-5678"

    payload = load_fixture(EDIT, cwd=str(proj))
    payload["tool_input"].update(file_path=env_path, old_string=old, new_string=new)
    payload["tool_response"].update(
        filePath=env_path, oldString=old, newString=new, originalFile=old + "\n",
        structuredPatch=[{"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1,
                          "lines": ["-" + old, "+" + new]}],
    )
    result = run_hook(payload)

    assert result.returncode == 0 and result.stdout == b""
    for f in spool_files(home):
        text = f.read_text(encoding="utf-8")
        assert "old-plain-value-1234" not in text
        assert "new-plain-value-5678" not in text


# CLAUDE.md 절대 규칙 보조: hook.py는 표준 라이브러리만 import한다.
# M2부터 hook.py는 같은 폴더의 snapshot.py를 스크립트 옆 모듈로 import한다 → snapshot.py도 표준 라이브러리만 써야 한다.

SIBLINGS = {"snapshot"}


def _imports(path):
    modules = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path.name}는 상대 import를 쓰지 않는다 (스크립트로 직접 실행됨)"
            modules.add(node.module.split(".")[0])
    modules.discard("__future__")
    return modules


def test_hook_imports_stdlib_only():
    modules = _imports(HOOK)
    assert modules - SIBLINGS <= set(sys.stdlib_module_names), modules - SIBLINGS - set(sys.stdlib_module_names)
    for name in modules & SIBLINGS:
        sibling = _imports(HOOK.with_name(f"{name}.py"))
        assert sibling <= set(sys.stdlib_module_names), (name, sibling - set(sys.stdlib_module_names))
