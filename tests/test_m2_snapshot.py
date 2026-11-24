"""M2 인수 테스트: Git 스냅샷과 변경 귀속 (PRD 6장, 12장 중 Git 관련 항목).

테스트가 전제하는 구현 계약:
- Hook은 UserPromptSubmit·Stop에서만 스냅샷을 떠 스풀 기록의 `snapshot` 필드에 남긴다 (payload 밖, 중복 제거에 영향 없음).
    성공: {"tree": "<40hex>", "ms": n}  /  건너뜀: {"skipped": "not_git" | "disabled" | "timeout" | "error", ...}
- ingest는 새 턴의 UserPromptSubmit 트리를 turns.tree_before, Stop 트리를 turns.tree_after에 넣고,
  Stop마다 그 턴의 file_changes(path, change_type, patch, attribution)를 다시 계산한다.
- 이전 턴 tree_after와 다음 턴 tree_before의 차이는 다음 턴에 attribution='user'로 붙는다.
- 경로는 프로젝트 루트 기준 상대 경로(`/` 구분자). 프로젝트 밖 파일은 절대 경로(`/` 구분자).
- change_type: added | modified | deleted

테스트용 리포는 모두 tmp 안에 만든다. 사용자 리포를 건드리지 않는다.
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

from conftest import (HOOK, cli, db, git, ingest, load_fixture, make_repo, run_hook, spool_files)

# 세션 afa7e60d, 턴 1035de9a: Bash로 PRD.md를 docs/로 옮기고 CLAUDE.md를 Edit한 실제 턴
T1_UPS = "UserPromptSubmit_none_20261104T155824_325090.json"
T1_BASH = "PostToolUse_Bash_20261104T155827_976661.json"
T1_EDIT = "PostToolUse_Edit_20261104T155828_130679.json"
T1_STOP = "Stop_none_20261104T155831_668276.json"

# 세션 3eb89d5e의 연속된 두 턴 (32841fcf, 94cf1b97)
A1_UPS = "UserPromptSubmit_none_20261104T160337_250224.json"
A1_EDIT = "PostToolUse_Edit_20261104T160342_682329.json"
A1_STOP = "Stop_none_20261104T160346_471437.json"
A2_UPS = "UserPromptSubmit_none_20261104T160357_212704.json"
A2_STOP = "Stop_none_20261104T160412_300739.json"

# 세션 2fe0d3c5: Stop 뒤 백그라운드 작업 완료 알림이 와서 같은 턴이 다시 열리고 다시 Stop
N_UPS = "UserPromptSubmit_none_20261104T170327_050000.json"
N_STOP1 = "Stop_none_20261104T170403_458000.json"
N_NOTIFY = "UserPromptSubmit_none_20261104T170406_427000.json"
N_STOP2 = "Stop_none_20261104T170416_770000.json"

TREE_LEN = 40


# ---------- 도우미 ----------

def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def hook(name: str, proj: Path, **overrides) -> None:
    payload = load_fixture(name, cwd=str(proj), **overrides)
    result = run_hook(payload)
    assert result.returncode == 0 and result.stdout == b"", name


def hook_edit(name: str, proj: Path, target: Path) -> dict:
    """Edit fixture의 대상 파일을 target으로 바꿔 Hook을 실행하고, 쓰인 tool_input을 돌려준다."""
    payload = load_fixture(name, cwd=str(proj))
    payload["tool_input"] = dict(payload["tool_input"], file_path=str(target))
    payload["tool_response"] = dict(payload["tool_response"], filePath=str(target))
    result = run_hook(payload)
    assert result.returncode == 0 and result.stdout == b"", name
    return payload["tool_input"]


def apply_edit(target: Path, tool_input: dict) -> None:
    """Claude Edit 도구가 한 일을 디스크에 재현한다."""
    text = target.read_text(encoding="utf-8")
    assert tool_input["old_string"] in text
    write(target, text.replace(tool_input["old_string"], tool_input["new_string"], 1))


def records(home: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in spool_files(home)]


def changes(home: Path) -> dict[str, dict]:
    conn = db(home)
    rows = conn.execute(
        "SELECT fc.*, t.ordinal FROM file_changes fc JOIN turns t ON t.id = fc.turn_id ORDER BY fc.path"
    ).fetchall()
    conn.close()
    out = {}
    for r in rows:
        assert r["path"] not in out, f"같은 파일이 두 번 기록됨: {r['path']}"
        out[r["path"]] = dict(r)
    return out


def user_git_state(repo: Path) -> dict:
    return {
        "status": git(repo, "status", "--porcelain=v1", "-uall"),
        "staged": git(repo, "diff", "--cached"),
        "unstaged": git(repo, "diff"),
        "head": git(repo, "rev-parse", "HEAD"),
        "branch": git(repo, "branch", "--show-current"),
        "stash": git(repo, "stash", "list"),
    }


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def repo_with_prd(tmp_path: Path) -> Path:
    """T1 턴의 시작 상태: 루트에 PRD.md, CLAUDE.md에 Edit 전 문장."""
    proj = make_repo(tmp_path / "proj")
    edit = load_fixture(T1_EDIT)["tool_input"]
    write(proj / "CLAUDE.md", f"# VibeLog\n\n## 현재 단계\n\n{edit['old_string']}\n- 완료: 없음\n")
    write(proj / "PRD.md", "# PRD\n\n본문\n")
    git(proj, "add", "-A")
    git(proj, "commit", "-q", "-m", "docs")
    return proj


# PRD 12: 스냅샷 후 사용자의 `git status`와 staging 영역이 그대로다.

def test_snapshot_leaves_user_git_state_untouched(home, tmp_path):
    proj = make_repo(tmp_path / "proj", n_files=3)
    cli("add", str(proj))
    write(proj / "pkg0" / "mod0.py", "VALUE = 'staged'\n")
    git(proj, "add", "pkg0/mod0.py")
    write(proj / "pkg0" / "mod1.py", "VALUE = 'unstaged'\n")
    write(proj / "scratch.txt", "untracked\n")

    before = user_git_state(proj)
    index_before = sha(proj / ".git" / "index")

    hook(A1_UPS, proj)
    write(proj / "ai_made.py", "print('hi')\n")
    hook(A1_STOP, proj)

    # git status는 인덱스 stat을 갱신할 수 있으므로, 인덱스 바이트를 먼저 비교한다
    assert sha(proj / ".git" / "index") == index_before
    assert not list((proj / ".git").glob("*.lock"))
    after = user_git_state(proj)
    assert set(after["status"].splitlines()) == set(before["status"].splitlines()) | {"?? ai_made.py"}
    for key in ("staged", "unstaged", "head", "branch", "stash"):
        assert after[key] == before[key], key


def test_tree_recorded_only_for_prompt_and_stop(home, tmp_path):
    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))

    hook(T1_UPS, proj)
    hook(T1_BASH, proj)
    hook(T1_STOP, proj)

    by_event = {r["payload"]["hook_event_name"]: r for r in records(home)}
    for event in ("UserPromptSubmit", "Stop"):
        tree = by_event[event]["snapshot"]["tree"]
        assert len(tree) == TREE_LEN and int(tree, 16) >= 0, event
    assert "snapshot" not in by_event["PostToolUse"]


# PRD 12: 신규 미추적 파일 추가를 턴 diff에서 감지한다.

def test_untracked_new_file_detected_in_turn_diff(home, tmp_path):
    proj = make_repo(tmp_path / "proj", n_files=3)
    cli("add", str(proj))

    hook(A1_UPS, proj)
    write(proj / "src" / "new_module.py", "def hello():\n    return 'world'\n")
    hook(A1_STOP, proj)
    ingest()

    rows = changes(home)
    assert set(rows) == {"src/new_module.py"}
    row = rows["src/new_module.py"]
    assert row["change_type"] == "added"
    assert row["attribution"] == "correlated"
    assert "+def hello():" in row["patch"]

    conn = db(home)
    turn = conn.execute("SELECT * FROM turns").fetchone()
    assert len(turn["tree_before"]) == TREE_LEN and len(turn["tree_after"]) == TREE_LEN
    assert turn["tree_before"] != turn["tree_after"]


# PRD 12: Claude Edit `tool_input`과 일치하는 변경은 observed, Bash로 생긴 변경은 correlated로 분류된다.

def test_edit_is_observed_and_bash_change_is_correlated(home, tmp_path):
    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))

    hook(T1_UPS, proj)
    # Bash: mkdir -p docs && mv PRD.md docs/PRD.md
    (proj / "docs").mkdir()
    (proj / "PRD.md").rename(proj / "docs" / "PRD.md")
    hook(T1_BASH, proj)
    tool_input = load_fixture(T1_EDIT)["tool_input"]
    apply_edit(proj / "CLAUDE.md", tool_input)
    hook_edit(T1_EDIT, proj, proj / "CLAUDE.md")
    hook(T1_STOP, proj)
    ingest()

    rows = changes(home)
    assert set(rows) == {"CLAUDE.md", "PRD.md", "docs/PRD.md"}
    assert rows["CLAUDE.md"]["attribution"] == "observed"
    assert rows["CLAUDE.md"]["change_type"] == "modified"
    assert "+" + tool_input["new_string"] in rows["CLAUDE.md"]["patch"]
    assert rows["PRD.md"]["attribution"] == "correlated"
    assert rows["PRD.md"]["change_type"] == "deleted"
    assert rows["docs/PRD.md"]["attribution"] == "correlated"
    assert rows["docs/PRD.md"]["change_type"] == "added"


def test_edit_plus_extra_unexplained_lines_is_correlated(home, tmp_path):
    """Edit한 파일이라도 tool_input으로 설명되지 않는 줄이 더 바뀌었으면(포매터 등) observed가 아니다."""
    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))

    hook(T1_UPS, proj)
    tool_input = load_fixture(T1_EDIT)["tool_input"]
    apply_edit(proj / "CLAUDE.md", tool_input)
    hook_edit(T1_EDIT, proj, proj / "CLAUDE.md")
    write(proj / "CLAUDE.md", (proj / "CLAUDE.md").read_text(encoding="utf-8") + "- 포매터가 붙인 줄\n")
    hook(T1_STOP, proj)
    ingest()

    assert changes(home)["CLAUDE.md"]["attribution"] == "correlated"


# PRD 12: 턴 사이에 내가 직접 고친 파일은 attribution=user로 기록되고 AI 변경에 섞이지 않는다.

def test_user_edit_between_turns_is_user_and_not_mixed_into_ai(home, tmp_path):
    proj = make_repo(tmp_path / "proj", n_files=3)
    cli("add", str(proj))

    hook(A1_UPS, proj)
    write(proj / "ai_first.py", "A = 1\n")
    hook(A1_STOP, proj)

    write(proj / "pkg0" / "mod0.py", "VALUE = 'fixed by me'\n")  # 턴 사이 사용자 수정

    hook(A2_UPS, proj)
    write(proj / "ai_second.py", "B = 2\n")
    hook(A2_STOP, proj)
    ingest()

    rows = changes(home)
    assert rows["ai_first.py"]["ordinal"] == 1 and rows["ai_first.py"]["attribution"] == "correlated"
    assert rows["ai_second.py"]["ordinal"] == 2 and rows["ai_second.py"]["attribution"] == "correlated"
    user = rows["pkg0/mod0.py"]
    assert user["attribution"] == "user"
    assert user["ordinal"] == 2  # 다음 턴 시작 전에 생긴 변경으로 기록
    assert "+VALUE = 'fixed by me'" in user["patch"]
    ai_rows = [r for r in rows.values() if r["attribution"] != "user"]
    assert all(r["path"] != "pkg0/mod0.py" for r in ai_rows)


def test_reopened_turn_recomputes_changes_without_duplicates(home, tmp_path):
    proj = make_repo(tmp_path / "proj", n_files=3)
    cli("add", str(proj))

    hook(N_UPS, proj)
    write(proj / "first.py", "X = 1\n")
    hook(N_STOP1, proj)
    hook(N_NOTIFY, proj)  # 백그라운드 작업 완료 알림 → 같은 턴이 다시 열림
    write(proj / "first.py", "X = 2\n")
    write(proj / "second.py", "Y = 1\n")
    hook(N_STOP2, proj)
    ingest()

    conn = db(home)
    assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1
    rows = changes(home)  # changes()가 같은 경로 중복을 막는다
    assert set(rows) == {"first.py", "second.py"}
    assert rows["first.py"]["change_type"] == "added"
    assert "+X = 2" in rows["first.py"]["patch"] and "X = 1" not in rows["first.py"]["patch"]


def test_concurrent_sessions_in_same_repo_are_uncertain(home, tmp_path):
    proj = make_repo(tmp_path / "proj", n_files=3)
    cli("add", str(proj))

    hook(A1_UPS, proj)     # 세션 3eb89d5e
    hook(T1_UPS, proj)     # 세션 afa7e60d가 같은 리포에서 동시에 작업
    write(proj / "who_made_this.py", "Z = 1\n")
    hook(T1_STOP, proj)
    hook(A1_STOP, proj)
    ingest()

    conn = db(home)
    rows = conn.execute("SELECT * FROM file_changes WHERE path = 'who_made_this.py'").fetchall()
    assert len(rows) == 2  # 두 세션의 턴 모두에서 보인다
    assert {r["attribution"] for r in rows} == {"uncertain"}


# PRD 10장·CLAUDE.md: 제외 경로의 내용은 DB에 들어가지 않는다.

def test_excluded_paths_are_not_stored(home, tmp_path):
    proj = make_repo(tmp_path / "proj", n_files=3)
    write(proj / ".vibelogignore", "private/\n")
    git(proj, "add", "-A")
    git(proj, "commit", "-q", "-m", "ignore")
    cli("add", str(proj))

    hook(A1_UPS, proj)
    write(proj / ".env", "API_TOKEN=plain-env-value-1234\n")
    write(proj / "private" / "diary.txt", "very-private-diary-text\n")
    write(proj / "app.py", "print('ok')\n")
    hook(A1_STOP, proj)
    ingest()

    assert set(changes(home)) == {"app.py"}
    dump = "\n".join(db(home).iterdump())
    assert "plain-env-value-1234" not in dump
    assert "very-private-diary-text" not in dump


# PRD 12: 프로젝트 밖 파일 수정은 스냅샷 diff가 아니라 `tool_input` 근거로만 저장되고, 제외 경로면 저장되지 않는다.

def test_outside_project_edit_stored_from_tool_input_only(home, tmp_path):
    proj = make_repo(tmp_path / "proj", n_files=3)
    cli("add", str(proj))
    outside = tmp_path / "elsewhere" / "notes.md"
    outside_env = tmp_path / "elsewhere" / ".env"

    hook(A1_UPS, proj)
    tool_input = hook_edit(A1_EDIT, proj, outside)
    hook_edit(A1_EDIT, proj, outside_env)
    hook(A1_STOP, proj)
    ingest()

    rows = changes(home)
    assert set(rows) == {outside.as_posix()}
    row = rows[outside.as_posix()]
    assert row["attribution"] == "observed"
    assert row["change_type"] == "modified"
    assert "+" + tool_input["new_string"].splitlines()[-1] in row["patch"]  # Edit이 추가한 줄


# PRD 6장: Git이 아닌 폴더는 스냅샷 없이 수집만 한다 (Claude tool_input이 유일한 근거).

def test_non_git_folder_skips_snapshot_and_uses_tool_input(home, tmp_path):
    proj = tmp_path / "plain"
    proj.mkdir()
    cli("add", str(proj))
    target = proj / "README.md"

    hook(A1_UPS, proj)
    tool_input = hook_edit(A1_EDIT, proj, target)
    hook(A1_STOP, proj)

    snaps = [r.get("snapshot") for r in records(home) if r["payload"]["hook_event_name"] in ("UserPromptSubmit", "Stop")]
    assert snaps and all(s == {"skipped": "not_git"} for s in snaps)

    ingest()
    conn = db(home)
    turn = conn.execute("SELECT * FROM turns").fetchone()
    assert turn["tree_before"] is None and turn["tree_after"] is None
    rows = changes(home)
    assert set(rows) == {"README.md"}
    assert rows["README.md"]["attribution"] == "observed"
    assert "+" + tool_input["new_string"].splitlines()[-1] in rows["README.md"]["patch"]


# PRD 6장: git add -A가 2초를 넘으면 그 프로젝트는 스냅샷을 끈다.

def _set_snapshot(path: Path, **fields) -> None:
    record = json.loads(path.read_text(encoding="utf-8"))
    record["snapshot"].update(fields)
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def test_slow_warm_snapshot_disables_project_snapshots(home, tmp_path):
    proj = make_repo(tmp_path / "proj", n_files=3)
    cli("add", str(proj))

    hook(A1_UPS, proj)   # 첫 스냅샷: 캐시를 만드는 cold 실행
    hook(A1_STOP, proj)  # 캐시를 쓰는 warm 실행
    first, second = spool_files(home)
    assert json.loads(first.read_text(encoding="utf-8"))["snapshot"].get("cold") is True
    assert "cold" not in json.loads(second.read_text(encoding="utf-8"))["snapshot"]
    _set_snapshot(second, ms=2500)  # 큰 리포에서 느렸던 것으로 만든다
    ingest()

    conn = db(home)
    assert conn.execute("SELECT snapshot_enabled FROM projects").fetchone()[0] == 0
    registry = json.loads((home / "projects.json").read_text(encoding="utf-8"))
    assert registry["projects"][0]["snapshot_enabled"] is False

    hook(A2_UPS, proj)
    [nxt] = records(home)
    assert nxt["snapshot"] == {"skipped": "disabled"}


def test_slow_or_timed_out_cold_snapshot_does_not_disable(home, tmp_path):
    """캐시를 처음 만드는 실행은 모든 파일을 해시하므로 느린 게 정상이다 (sample-game: cold 2.3초, warm 0.1초)."""
    proj = make_repo(tmp_path / "proj", n_files=3)
    cli("add", str(proj))

    hook(A1_UPS, proj)
    [path] = spool_files(home)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["snapshot"] = {"skipped": "timeout", "ms": 3014, "cold": True}
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    ingest()

    assert db(home).execute("SELECT snapshot_enabled FROM projects").fetchone()[0] == 1


def test_ingest_prepares_snapshot_cache_so_hook_runs_warm(home, tmp_path):
    """Hook의 3초 제한 안에서 cold 실행이 끝나지 않는 리포도 워커가 캐시를 미리 만들어 두면 warm으로 돈다."""
    proj = make_repo(tmp_path / "proj", n_files=3)
    cli("add", str(proj))

    ingest()  # 스풀이 비어 있어도 캐시를 준비한다
    hook(A1_UPS, proj)

    [record] = records(home)
    assert len(record["snapshot"]["tree"]) == TREE_LEN
    assert "cold" not in record["snapshot"]


def test_same_size_edit_in_same_timestamp_as_cached_index_is_detected(home, tmp_path):
    """캐시 인덱스와 같은 시각에 같은 크기로 바뀐 파일도 잡는다 (git racy-index 검사가 캐시 인덱스의 시각을 봐야 한다).

    파일의 크기·수정 시각이 이전 스냅샷 때와 같으면 git은 인덱스 시각보다 늦지 않은 항목만 다시 해시한다.
    캐시를 복사할 때 수정 시각이 '지금'으로 바뀌면 이 검사가 꺼져 변경을 놓친다 (실제로 같은 초 안의 수정에서 간헐 발생).
    """
    import os
    import time

    from vibelog import snapshot

    proj = make_repo(tmp_path / "proj", n_files=1)
    tmp = home / "tmp"
    target = proj / "same.py"
    t0 = time.time() - 100
    write(target, "X = 1\n")
    os.utime(target, (t0, t0))
    first = snapshot.take(str(proj), str(tmp), "p", "one")

    write(target, "X = 2\n")                 # 같은 크기
    os.utime(target, (t0, t0))               # 같은 수정 시각
    os.utime(snapshot.cache_path(str(tmp), "p"), (t0, t0))  # 캐시 인덱스도 같은 시각에 쓰인 것으로
    second = snapshot.take(str(proj), str(tmp), "p", "two")

    assert first["tree"] != second["tree"]
    [(kind, path, patch)] = snapshot.diff(str(proj), first["tree"], second["tree"])
    assert path == "same.py" and "+X = 2" in patch


# CLAUDE.md: git commit/stash/checkout/reset/실제 인덱스 add를 코드에서 호출하지 않는다. shell=True 금지.

def test_git_calls_use_only_allowed_subcommands():
    forbidden = {"commit", "stash", "checkout", "reset", "switch", "restore", "merge", "rebase", "push", "pull"}
    for path in (HOOK.with_name("snapshot.py"), HOOK.with_name("ingest.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant) \
                    and node.elts[0].value == "git":
                words = {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
                assert not words & forbidden, (path.name, words)
            if isinstance(node, ast.keyword) and node.arg == "shell":
                assert isinstance(node.value, ast.Constant) and node.value.value is False, path.name
