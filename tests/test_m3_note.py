"""M3 인수 테스트: 노트 생성 (PRD 7장, 12장 중 노트 관련 항목).

테스트가 전제하는 구현 계약:
- `vibelog note [--session <id|접두사>] [--commit <sha>] [--since 2h]`. 시작할 때 스풀을 먼저 비운다.
- 자료 파일: `%LOCALAPPDATA%\\VibeLog\\tmp\\note-<note_id>\\context.md`, `prompt.md`.
  context.md의 근거 ID 표기: `[E<n>] 질문`, `[E<n>] 명령 · 테스트 · 성공|실패`, `[E<n>] AI 답변`, `### [F<n>] <경로>`(diff 전문).
- `claude -p`는 `vibelog.note._spawn(cmd, input=bytes, cwd=, env=, timeout=)` 한 곳에서 실행한다. 테스트는 이것을 바꿔 끼운다.
  출력은 `--output-format json`의 봉투 {"type": "result", "subtype", "is_error", "result": "<노트 JSON 문자열>"}.
- 결과: notes 행(status = pending | draft), note_evidence 행, `%LOCALAPPDATA%\\VibeLog\\notes\\<note_id>.md`.
  body_json = {"note": {...검사 후 노트...}, "refs": {"E1": {"type": "event", "id": ...}, ...}, ...}

테스트용 리포는 모두 tmp 안에 만든다. 실제 `claude -p`는 호출하지 않는다.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

import pytest

from conftest import HOOK, cli, db, git, ingest, load_fixture, make_repo, run_hook, same_path
from test_m2_snapshot import (A1_STOP, A1_UPS, A2_STOP, A2_UPS, T1_BASH, T1_EDIT, T1_STOP, T1_UPS, apply_edit, hook, hook_edit,
                              repo_with_prd, write)

T1_END = "SessionEnd_none_20261104T160123_464371.json"      # 세션 afa7e60d 종료
A_END = "SessionEnd_none_20261104T161136_118375.json"       # 세션 3eb89d5e 종료
Q_UPS = "UserPromptSubmit_none_20261104T161231_446069.json"  # 세션 284662ec: "안녕" 한 턴뿐인 질문 세션
Q_STOP = "Stop_none_20261104T161236_659248.json"
Q_END = "SessionEnd_none_20261104T161240_728370.json"
FAIL_BASH = "PostToolUseFailure_Bash_20261104T161858_300125.json"

SECTIONS = ["## 내 메모", "### 요약", "### 내가 한 질문", "### 작업 흐름", "### 변경 파일", "### 구조와 데이터 흐름",
            "### 핵심 코드", "### 결정과 이유", "### 시도와 실패", "### 트러블슈팅", "### 검증", "### 남은 일", "### 프롬프트 점수"]


# ---------- 가짜 claude -p ----------

class FakeClaude:
    """note._spawn 대역. outputs의 각 항목: dict(노트 JSON) | str(result 텍스트) | callable(prompt) | CompletedProcess."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls: list[dict] = []

    def __call__(self, cmd, *, input, cwd, env, timeout):
        prompt = input.decode("utf-8")
        self.calls.append({"cmd": list(cmd), "cwd": cwd, "env": dict(env), "prompt": prompt})
        out = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        if callable(out):
            out = out(prompt)
        if isinstance(out, subprocess.CompletedProcess):
            return out
        text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
        envelope = {"type": "result", "subtype": "success", "is_error": False, "result": text}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(envelope, ensure_ascii=False).encode("utf-8"), b"")


def ids(prompt: str, pattern: str) -> list[str]:
    """자료(context.md) 부분에서만 찾는다. 지시문에도 `[F2]` 같은 예시가 있다."""
    return re.findall(pattern, prompt.split("# 작업 자료", 1)[1])


def note_json(prompt: str, **overrides) -> dict:
    """자료에 있는 근거 ID를 인용하는 정상 노트."""
    question = ids(prompt, r"\[(E\d+)\] 질문")[0]
    files = ids(prompt, r"\[(F\d+)\]")
    body = {
        "title": "PRD를 docs로 옮기고 단계 갱신",
        "goal": {"text": "PRD 위치 정리", "evidence_refs": [question]},
        "summary": {"text": "PRD를 옮기고 CLAUDE.md를 고쳤다", "evidence_refs": [question, *files[:1]]},
        "timeline": [{"text": "PRD를 docs/로 옮겼다", "evidence_refs": [question]},
                     {"text": "CLAUDE.md 단계를 고쳤다", "evidence_refs": files[:1]}],
        "changes": [{"file": "CLAUDE.md", "what": "현재 단계 문장 수정", "why": "M0 착수", "evidence_refs": files[:1]}],
        "architecture": {"text": "문서는 docs/ 아래에 둔다", "evidence_refs": files[:1]},
        "key_code": [],
        "decisions": [{"decision": "기준 문서를 docs/에 둔다", "reason": "문서를 한곳에 모은다",
                       "rejected": "루트에 그대로 둔다", "evidence_refs": [question]}],
        "mistakes": [],
        "verification": {"status": "미실행", "detail": "테스트 없음", "evidence_refs": []},
        "next_steps": [{"text": "docx 원본 위치 정리", "evidence_refs": [question]}],
        "prompt_review": {
            "rubric": [{"criterion": c, "score": 15, "comment": "옮길 위치가 분명했다", "evidence_refs": [question]}
                       for c in ("목표 명확성", "맥락·제약 제공", "범위 적절성", "완료 기준", "재지시 적음")],
            "strengths": [], "improvements": [], "better_prompt": "PRD.md를 docs/로 옮겨줘"},
    }
    body.update(overrides)
    return body


@pytest.fixture
def note_mod():
    from vibelog import note

    return note


def use_claude(monkeypatch, note_mod, *outputs) -> FakeClaude:
    fake = FakeClaude(*outputs)
    monkeypatch.setattr(note_mod, "_spawn", fake)
    return fake


# ---------- 세션 만들기 (실제 Hook fixture) ----------

def run_payload(payload: dict) -> None:
    result = run_hook(payload)
    assert result.returncode == 0 and result.stdout == b""


def bash_event(proj: Path, command: str, stdout: str, failed: bool = False) -> dict:
    """T1 턴 안에서 실행된 명령. 성공은 PostToolUse Bash, 실패는 PostToolUseFailure Bash fixture를 쓴다."""
    t1 = load_fixture(T1_BASH)
    if failed:
        payload = load_fixture(FAIL_BASH, cwd=str(proj), session_id=t1["session_id"], prompt_id=t1["prompt_id"])
        payload["tool_input"] = dict(payload["tool_input"], command=command)
        payload["error"] = "Exit code 1\n" + stdout
    else:
        payload = load_fixture(T1_BASH, cwd=str(proj))
        payload["tool_input"] = dict(payload["tool_input"], command=command)
        payload["tool_response"] = dict(payload["tool_response"], stdout=stdout)
    payload["tool_use_id"] = f"toolu_test_{abs(hash((command, stdout))) % 10**12}"
    return payload


def t1_session(tmp_path: Path, extra: list[dict] | None = None, end: bool = True) -> Path:
    """세션 afa7e60d 턴 1: Bash로 PRD.md를 docs/로 옮기고 CLAUDE.md를 Edit. extra는 Stop 전에 넣을 이벤트."""
    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    hook(T1_UPS, proj)
    (proj / "docs").mkdir()
    (proj / "PRD.md").rename(proj / "docs" / "PRD.md")
    hook(T1_BASH, proj)
    apply_edit(proj / "CLAUDE.md", load_fixture(T1_EDIT)["tool_input"])
    hook_edit(T1_EDIT, proj, proj / "CLAUDE.md")
    for payload in extra or []:
        run_payload(payload)
    hook(T1_STOP, proj)
    if end:
        hook(T1_END, proj)
    return proj


def only_note(home: Path) -> dict:
    rows = db(home).execute("SELECT * FROM notes").fetchall()
    assert len(rows) == 1, [dict(r) for r in rows]
    return dict(rows[0])


def body(home: Path) -> dict:
    return json.loads(only_note(home)["body_json"])


def note_dir(home: Path, note_id: str) -> Path:
    return home / "tmp" / f"note-{note_id}"


def markdown(home: Path, note_id: str) -> str:
    return (home / "notes" / f"{note_id}.md").read_text(encoding="utf-8")


# ---------- 생성 흐름 ----------

def test_default_note_writes_context_db_rows_and_markdown(home, tmp_path, monkeypatch, note_mod):
    proj = t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, note_json)

    result = cli("note")

    row = only_note(home)
    assert row["status"] == "draft" and row["content_hash"]
    context = (note_dir(home, row["id"]) / "context.md").read_text(encoding="utf-8")
    prompt = (note_dir(home, row["id"]) / "prompt.md").read_text(encoding="utf-8")
    assert "PRD를 docs/로 옮기고" in context                    # 내가 한 질문
    assert "mv PRD.md docs/PRD.md" in context                   # Bash 명령
    for path in ("CLAUDE.md", "docs/PRD.md", "PRD.md"):
        assert re.search(r"\[F\d+\] " + re.escape(path) + r"\b", context), path
    assert '"evidence_refs"' in prompt                          # 출력 JSON 스키마
    assert fake.calls[0]["prompt"].startswith(prompt) and context in fake.calls[0]["prompt"]

    # 근거 ID → 실제 DB 행
    data = json.loads(row["body_json"])
    conn = db(home)
    evidence = conn.execute("SELECT * FROM note_evidence WHERE note_id = ?", (row["id"],)).fetchall()
    assert evidence
    for ev in evidence:
        table = {"event": "events", "file_change": "file_changes"}[ev["ref_type"]]
        assert conn.execute(f"SELECT 1 FROM {table} WHERE id = ?", (ev["ref_id"],)).fetchone(), dict(ev)
    assert {r["type"] for r in data["refs"].values()} == {"event", "file_change"}

    # 진행 표시: claude -p를 기다리는 동안 무엇을 하는지 먼저 보여준다
    assert "생성 중" in result.output
    assert result.output.index("생성 중") < result.output.index("노트 생성:")

    md = markdown(home, row["id"])
    positions = [md.index(s) for s in SECTIONS]
    assert positions == sorted(positions)
    assert md.startswith("# PRD를 docs로 옮기고 단계 갱신")
    assert "PRD를 docs/로 옮기고" in md                          # 질문은 DB에서 그대로
    # 근거 ID는 노트에 보이지 않는다 (2026-12-02 사용자 요청). 근거 연결은 note_evidence에 남는다
    assert "근거 목록" not in md and not re.search(r"`[EF]\d+", md), md
    assert str(home / "notes" / f"{row['id']}.md") in result.output


# PRD 12: `VIBELOG_DISABLE=1`로 실행한 `claude -p` 세션은 수집되지 않는다. (실행 쪽: 환경 변수와 읽기 전용 도구)

def test_claude_runs_readonly_from_project_root_with_disable_env(home, tmp_path, monkeypatch, note_mod):
    proj = t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, note_json)

    cli("note")

    [call] = fake.calls
    cmd = call["cmd"]
    assert "-p" in cmd
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert cmd[cmd.index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert cmd[cmd.index("--tools") + 1] == "Read,Grep,Glob"
    assert cmd[cmd.index("--model") + 1] == "sonnet"  # 사용량 보호: 노트는 모두 Sonnet이 쓴다 (2026-12-02 사용자 결정)
    assert call["env"]["VIBELOG_DISABLE"] == "1"
    assert same_path(call["cwd"], proj)


def test_note_py_runs_subprocesses_safely():
    """CLAUDE.md: shell=False, 사용자 Git 상태를 바꾸는 git 하위 명령 금지."""
    forbidden = {"commit", "stash", "checkout", "reset", "switch", "restore", "merge", "rebase", "push", "pull", "add"}
    tree = ast.parse(HOOK.with_name("note.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant) \
                and node.elts[0].value == "git":
            words = {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
            assert not words & forbidden, words
        if isinstance(node, ast.keyword) and node.arg == "shell":
            assert isinstance(node.value, ast.Constant) and node.value.value is False


# PRD 12: 근거 ID가 없는 주장은 "추론"으로 표시된다.

def test_claims_without_valid_evidence_are_marked_inferred(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)

    def output(prompt):
        question = ids(prompt, r"\[(E\d+)\] 질문")[0]
        return note_json(
            prompt,
            architecture={"text": "근거 없이 한 설명", "evidence_refs": []},
            decisions=[{"decision": "없는 ID를 단 결정", "reason": "이유", "rejected": "", "evidence_refs": ["E999", question]}],
            mistakes=[{"attempt": "시도", "failure": "실패", "resolution": "", "evidence_refs": ["F77"]}],
        )

    use_claude(monkeypatch, note_mod, output)
    cli("note")

    note = body(home)["note"]
    assert note["goal"]["inferred"] is False and note["goal"]["evidence_refs"]
    assert note["changes"][0]["inferred"] is False
    assert note["architecture"]["inferred"] is True
    assert note["decisions"][0]["inferred"] is True
    assert "E999" not in note["decisions"][0]["evidence_refs"]
    assert note["mistakes"][0]["inferred"] is True and note["mistakes"][0]["evidence_refs"] == []

    md = markdown(home, only_note(home)["id"])
    assert md.count("(추론)") == 3
    assert "E999" not in md and "F77" not in md


# PRD 12: 노트에 작업 흐름, 결정과 이유, 남은 일이 들어가고, 근거 없는 결정도 "추론"으로 표시된다.

def test_note_documents_timeline_decisions_and_next_steps(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)

    def output(prompt):
        files = ids(prompt, r"\[(F\d+)\]")
        return note_json(prompt, decisions=[
            {"decision": "근거 있는 결정", "reason": "기록에 있다", "rejected": "버린 대안", "evidence_refs": files[:1]},
            {"decision": "근거 없는 결정", "reason": "추측이다", "rejected": "", "evidence_refs": []},
        ])

    use_claude(monkeypatch, note_mod, output)
    cli("note")

    data = body(home)["note"]
    assert [d["inferred"] for d in data["decisions"]] == [False, True]
    assert data["timeline"][0]["inferred"] is False and data["next_steps"][0]["inferred"] is False
    assert "concepts" not in data and "quiz" not in data and "rationale" not in data

    md = markdown(home, only_note(home)["id"])
    timeline = md.split("### 작업 흐름")[1].split("###")[0]
    assert timeline.index("PRD를 docs/로 옮겼다") < timeline.index("CLAUDE.md 단계를 고쳤다")
    decisions = md.split("### 결정과 이유")[1].split("###")[0]
    assert "근거 있는 결정" in decisions and "버린 대안" in decisions
    assert decisions.split("근거 없는 결정")[1].splitlines()[0].count("(추론)") == 1
    assert "docx 원본 위치 정리" in md.split("### 남은 일")[1].split("###")[0]
    assert "배운 개념" not in md and "자기 점검" not in md


# PRD 12: AI가 "테스트 통과"라고 써도 테스트 로그가 없으면 verification=미실행이다.

def test_verification_is_unrun_without_test_logs(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)

    def output(prompt):
        question = ids(prompt, r"\[(E\d+)\] 질문")[0]
        return note_json(prompt, verification={"status": "실행", "detail": "테스트 통과", "evidence_refs": [question]})

    use_claude(monkeypatch, note_mod, output)
    cli("note")

    verification = body(home)["note"]["verification"]
    assert verification["status"] == "미실행"
    assert "통과" not in verification["detail"]
    section = markdown(home, only_note(home)["id"]).split("### 검증")[1].split("###")[0]
    assert "미실행" in section and "통과" not in section


def test_verification_follows_last_test_log(home, tmp_path, monkeypatch, note_mod):
    """테스트 로그가 있으면 상태는 마지막 테스트 실행 결과를 따른다. AI가 '실행'이라 해도 마지막이 실패면 '실패'."""
    proj_dir = tmp_path / "a"
    proj_dir.mkdir()
    proj = proj_dir / "proj"
    passing = bash_event(proj, "uv run pytest -q", "12 passed in 0.52s")
    failing = bash_event(proj, "uv run pytest -q", "1 failed, 11 passed in 0.61s", failed=True)
    t1_session(proj_dir, extra=[passing, failing])

    def output(prompt):
        tests = ids(prompt, r"\[(E\d+)\] 명령 · 테스트 · (?:성공|실패)")
        assert len(tests) == 2, prompt
        return note_json(prompt, verification={"status": "실행", "detail": "테스트 통과", "evidence_refs": tests[:1]})

    use_claude(monkeypatch, note_mod, output)
    cli("note")

    data = body(home)
    verification = data["note"]["verification"]
    assert verification["status"] == "실패"
    last = verification["evidence_refs"][-1]
    assert data["refs"][last]["type"] == "event"
    payload = json.loads(db(home).execute("SELECT payload_json FROM events WHERE id = ?",
                                          (data["refs"][last]["id"],)).fetchone()[0])
    assert payload["hook_event_name"] == "PostToolUseFailure"


def test_verification_passes_when_last_test_passed(home, tmp_path, monkeypatch, note_mod):
    proj_dir = tmp_path / "a"
    proj_dir.mkdir()
    proj = proj_dir / "proj"
    t1_session(proj_dir, extra=[bash_event(proj, "uv run pytest -q", "12 passed in 0.52s")])
    use_claude(monkeypatch, note_mod, note_json)  # AI는 '미실행'이라고 답한다

    cli("note")

    assert body(home)["note"]["verification"]["status"] == "실행"


# PRD 12: `.env` 내용과 토큰 패턴이 프롬프트 파일에 없다. (Notion 쪽은 M4)

def test_prompt_files_have_no_env_content_or_tokens(home, tmp_path, monkeypatch, note_mod):
    proj_dir = tmp_path / "a"
    proj_dir.mkdir()
    proj = proj_dir / "proj"
    env_value = "plain-env-value-1234"
    token = "sk-ant-api03-" + "Ab3" * 20
    t1_session(proj_dir, extra=[bash_event(proj, "cat .env", f"API_TOKEN={env_value}\n")], end=False)
    write(proj / ".env", f"API_TOKEN={env_value}\n")
    # 저장 전 마스킹을 빠져나간 토큰이 DB에 있다고 가정 (노트 단계에서 한 번 더 마스킹해야 한다)
    ingest()
    conn = db(home)
    conn.execute("UPDATE turns SET assistant_text = ?", (f"키는 {token} 입니다",))
    conn.commit()
    conn.close()
    hook(T1_END, proj)

    fake = use_claude(monkeypatch, note_mod, note_json)
    cli("note")

    row = only_note(home)
    texts = {
        "context.md": (note_dir(home, row["id"]) / "context.md").read_text(encoding="utf-8"),
        "prompt.md": (note_dir(home, row["id"]) / "prompt.md").read_text(encoding="utf-8"),
        "stdin": fake.calls[0]["prompt"],
        "markdown": markdown(home, row["id"]),
    }
    for name, text in texts.items():
        assert env_value not in text, name
        assert token not in text and "sk-ant-api03-Ab3" not in text, name
    assert "cat .env" in texts["context.md"]  # 명령은 남기고 출력만 뺀다


# PRD 7: 변경 파일이 0개이고 턴이 3개 미만인 세션은 기본 모드에서 건너뛴다. 노트가 있는 세션은 다시 만들지 않는다.

def test_default_mode_skips_question_only_and_already_noted_sessions(home, tmp_path, monkeypatch, note_mod):
    proj = t1_session(tmp_path)
    for name in (Q_UPS, Q_STOP, Q_END):
        hook(name, proj)
    fake = use_claude(monkeypatch, note_mod, note_json)

    first = cli("note")
    assert "284662ec" in first.output and "건너뜀" in first.output
    note_id = only_note(home)["id"]
    assert len(fake.calls) == 1

    cli("note")  # 이미 노트가 있음
    assert len(fake.calls) == 1

    cli("note", "--session", "afa7e60d")  # 지정하면 같은 노트를 다시 만든다
    assert len(fake.calls) == 2
    assert only_note(home)["id"] == note_id


# PRD 7: 실패하면 1회 재시도. claude -p를 못 쓰면 큐에 남겨 두었다가 다음 실행 때 처리한다.

def test_bad_output_retried_once_then_queued_and_processed_next_run(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, "노트를 못 만들었어요", {"title": 3})

    first = cli("note")

    assert len(fake.calls) == 2
    assert "재시도" in first.output
    row = only_note(home)
    assert row["status"] == "pending" and row["error"] and row["body_json"] is None
    assert not (home / "notes" / f"{row['id']}.md").exists()

    limited = subprocess.CompletedProcess([], 1, json.dumps(
        {"type": "result", "subtype": "success", "is_error": True, "result": "usage limit reached"}).encode(), b"")
    fake = use_claude(monkeypatch, note_mod, limited)
    cli("note")
    assert len(fake.calls) == 2
    assert "usage limit" in only_note(home)["error"]

    fake = use_claude(monkeypatch, note_mod, note_json)
    cli("note")  # 기본 모드: 세션은 이미 노트(대기)가 있으니 새로 만들지 않고, 대기 노트를 처리한다
    assert len(fake.calls) == 1
    row = only_note(home)
    assert row["status"] == "draft" and row["error"] is None
    assert (home / "notes" / f"{row['id']}.md").exists()


# PRD 7: diff가 총 60KB를 넘으면 파일별 stat만 넣고 핵심 파일 3개만 전문을 넣는다 (v1.10에서 5개 → 3개).

def test_large_diff_includes_stat_for_all_and_full_text_for_top3(home, tmp_path, monkeypatch, note_mod):
    proj = make_repo(tmp_path / "proj", n_files=1)
    cli("add", str(proj))
    hook(A1_UPS, proj)
    for i in range(8):  # 줄 수 60..130, 한 줄 약 98바이트 → 전체 약 75KB, 큰 5개 약 54KB
        lines = 60 + i * 10
        write(proj / f"big{i}.py", "".join(f"VALUE_{i}_{n} = '{'x' * 80}'\n" for n in range(lines)))
    hook(A1_STOP, proj)
    hook(A_END, proj)
    fake = use_claude(monkeypatch, note_mod, note_json)

    cli("note", "--session", "3eb89d5e")

    context = (note_dir(home, only_note(home)["id"]) / "context.md").read_text(encoding="utf-8")
    assert context == fake.calls[0]["prompt"][-len(context):]
    for i in range(8):
        assert f"big{i}.py" in context
    full = set(re.findall(r"### \[F\d+\] (big\d)\.py", context))
    assert full == {"big5", "big6", "big7"}
    assert len(context.encode("utf-8")) < 45_000  # 5개 전문이면 54KB를 넘는다


def test_changes_table_has_one_row_per_file(home, tmp_path, monkeypatch, note_mod):
    """같은 파일을 여러 턴에서 고치면 표에는 한 줄로 합치고 턴을 모두 적는다 (v1.10, 실사용 표가 3,400줄)."""
    proj = make_repo(tmp_path / "proj", n_files=1)
    cli("add", str(proj))
    hook(A1_UPS, proj)
    write(proj / "shared.py", "A = 1\n")
    hook(A1_STOP, proj)
    hook(A2_UPS, proj)
    write(proj / "shared.py", "A = 1\nB = 2\nC = 3\n")
    hook(A2_STOP, proj)
    hook(A_END, proj)
    use_claude(monkeypatch, note_mod, note_json)

    cli("note", "--session", "3eb89d5e")

    context = (note_dir(home, only_note(home)["id"]) / "context.md").read_text(encoding="utf-8")
    rows = [line for line in context.splitlines() if line.startswith("| F") and "shared.py" in line]
    assert len(rows) == 1, rows
    assert "1, 2" in rows[0] and "+3/-0" in rows[0], rows[0]  # 턴 1·2, 두 턴의 +/- 합계
    assert len(re.findall(r"### \[F\d+\] shared\.py", context)) == 1  # 전문도 파일당 한 번


def test_long_ai_answer_is_clipped(home, tmp_path, monkeypatch, note_mod):
    """AI 답변은 질문과 작업을 이해할 만큼만 (v1.10: 3,000자 → 1,000자)."""
    assert note_mod.MAX_ANSWER == 1_000


# 질문의 맥락: "ㄱㄱ" 같은 답은 바로 앞 Claude 메시지를 알아야 읽힌다 (2026-11-05 실사용 피드백)

def _flat(text: str) -> str:
    return " ".join(text.split())


def two_turn_session(tmp_path: Path) -> Path:
    """세션 3eb89d5e의 연속된 두 턴 (32841fcf → 94cf1b97)."""
    proj = make_repo(tmp_path / "proj", n_files=1)
    cli("add", str(proj))
    for name in (A1_UPS, A1_STOP, A2_UPS, A2_STOP, A_END):
        hook(name, proj)
    return proj


def test_questions_show_preceding_claude_message(home, tmp_path, monkeypatch, note_mod):
    two_turn_session(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)

    cli("note", "--session", "3eb89d5e")

    before = _flat(load_fixture(A1_STOP)["last_assistant_message"])[-40:]
    section = markdown(home, only_note(home)["id"]).split("### 내가 한 질문")[1].split("###")[0]
    turn1, turn2 = section.split("**턴 2**")
    assert "Claude:" not in turn1                       # 세션 첫 턴에는 앞선 메시지가 없다
    assert "Claude:" in turn2 and before in _flat(turn2)
    assert _flat(turn2).index(before) < _flat(turn2).index("나:")  # Claude 말 → 내 답 순서
    questions = body(home)["questions"]
    assert questions[0]["before"] is None
    assert questions[1]["before"]["ref"] in body(home)["refs"]


def test_preceding_message_outside_scope_is_included_with_evidence(home, tmp_path, note_mod):
    """--since·--commit처럼 앞 턴이 범위 밖이어도 그 턴의 Claude 메시지를 자료에 넣고 근거 ID를 붙인다."""
    two_turn_session(tmp_path)
    ingest()
    from vibelog import db as db_mod

    with db_mod.open_db() as conn:
        project = conn.execute("SELECT * FROM projects").fetchone()
        second = conn.execute("SELECT id FROM turns WHERE ordinal = 2").fetchone()["id"]
        material = note_mod.gather(conn, project, {"kind": "since", "since": "1h", "turn_ids": [second]})

    before = _flat(load_fixture(A1_STOP)["last_assistant_message"])[-40:]
    assert before in _flat(material.context)
    label, ordinal, question, prev = material.questions[0]
    assert ordinal == 2 and prev is not None
    prev_label, prev_text = prev
    assert material.refs[prev_label].type == "event" and before in _flat(prev_text)
    assert f"[{prev_label}] 직전 Claude 메시지" in material.context


# PRD 7: 범위 지정 --commit, --since

def test_commit_scope_selects_turns_that_touched_commit_files(home, tmp_path, monkeypatch, note_mod):
    proj = t1_session(tmp_path)
    hook(A1_UPS, proj)                       # 다른 세션이 다른 파일을 만든다
    write(proj / "other.py", "OTHER = 1\n")
    hook(A1_STOP, proj)
    git(proj, "add", "CLAUDE.md")
    git(proj, "commit", "-q", "-m", "claude.md")
    sha = git(proj, "rev-parse", "HEAD")
    monkeypatch.chdir(proj)
    fake = use_claude(monkeypatch, note_mod, note_json)

    cli("note", "--commit", sha[:10])

    scope = json.loads(only_note(home)["scope_json"])
    assert scope["kind"] == "commit" and scope["sha"] == sha
    turns = db(home).execute("SELECT t.id FROM turns t JOIN sessions s ON s.id = t.session_id"
                             " WHERE s.external_session_id LIKE 'afa7e60d%'").fetchall()
    assert scope["turn_ids"] == [t["id"] for t in turns]
    assert "CLAUDE.md" in fake.calls[0]["prompt"] and "other.py" not in fake.calls[0]["prompt"]


def test_since_scope_makes_note_from_recent_turns(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path, end=False)  # 끝나지 않은 세션도 --since로는 노트를 만든다
    use_claude(monkeypatch, note_mod, note_json)

    cli("note", "--since", "2h")

    row = only_note(home)
    assert json.loads(row["scope_json"])["kind"] == "since"
    assert row["status"] == "draft"


# vibelog sessions: 노트를 만들 세션을 고를 수 있게 보여준다

START_ONLY = "SessionStart_none_20261104T161144_627062.json"  # 세션 27978184: 턴 없이 시작만 함


def session_line(output: str, session: str) -> str:
    return next(line for line in output.splitlines() if f"  {session}  " in line)


def test_sessions_lists_recent_sessions_one_line_each(home, tmp_path, monkeypatch, note_mod):
    """세션마다 한 줄: 마지막 활동 시각, 세션 id(--session에 씀), 프로젝트, 도구(진행 중이면 *), 노트 상태,
    노트 제목(Notion 페이지와 같음) 또는 노트가 없으면 첫 질문."""
    proj = t1_session(tmp_path)
    for name in (Q_UPS, Q_STOP, Q_END):
        hook(name, proj)
    hook(START_ONLY, proj)
    use_claude(monkeypatch, note_mod, note_json)
    cli("note")

    output = cli("sessions").output

    noted = session_line(output, "afa7e60d")
    for text in ("proj", "Claude ", "draft", "PRD를 docs로 옮기고 단계 갱신"):
        assert text in noted, noted
    assert "PRD를 docs/로 옮기고" not in noted  # 노트가 있으면 질문 대신 노트 제목
    asked = session_line(output, "284662ec")
    for text in ("proj", " - ", "안녕"):
        assert text in asked, asked
    assert "27978184" not in output  # 턴이 없는 세션은 노트를 만들 수 없으니 보여주지 않는다
    assert len(output.splitlines()) == 2  # 세션당 한 줄, 노트 제목 줄 없음
    assert "Claude*" not in output  # 둘 다 종료된 세션

    # 최근 세션이 먼저, --limit으로 개수 제한
    assert output.index("284662ec") < output.index("afa7e60d")
    limited = cli("sessions", "--limit", "1").output
    assert "284662ec" in limited and "afa7e60d" not in limited


def test_sessions_sorts_and_shows_by_last_activity(home, tmp_path, monkeypatch, note_mod):
    """이어서 작업한(resume) 세션은 시작이 오래됐어도 마지막 활동 시각으로 보여주고 그 순서로 정렬한다.
    실사용(2026-12-01): 11-26에 시작한 세션을 이어서 작업했더니 오늘 작업이 11-26 줄에 묻혔다."""
    from datetime import datetime

    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    for name in (Q_UPS, Q_STOP, Q_END):
        hook(name, proj)
    hook(T1_UPS, proj)
    hook(T1_STOP, proj)  # afa7e60d가 마지막으로 활동
    ingest()
    with db(home) as conn:
        updated = conn.execute("UPDATE sessions SET started_at = '2026-01-02T03:04:05Z'"
                               " WHERE external_session_id LIKE 'afa7e60d%'").rowcount  # 오래전에 시작한 세션을 이어서 작업
    assert updated == 1

    output = cli("sessions").output

    assert output.index("afa7e60d") < output.index("284662ec")
    resumed = session_line(output, "afa7e60d")
    assert resumed.startswith(datetime.now().strftime("%m-%d")), resumed
    assert not resumed.startswith("01-02"), resumed


# 명령은 의도만 (2026-12-02 사용자 결정): 노트는 내가 한 질문과 작업을 파악하려는 것이라 명령 전문·성공 출력은 필요 없다

def test_commands_keep_intent_only(home, tmp_path, monkeypatch, note_mod):
    long_script = "for f in *.py; do\n  python -m pyflakes \"$f\" > /tmp/report-secondline.txt\ndone"
    proj = t1_session(tmp_path, extra=[
        bash_event(tmp_path / "proj", long_script, "SUCCESS-OUTPUT-SHOULD-NOT-APPEAR\n" * 50),
        bash_event(tmp_path / "proj", "echo " + "x" * 600, "ok"),
        bash_event(tmp_path / "proj", "uv run pytest -q", "FAILURE-OUTPUT-KEPT\n1 failed", failed=True),
    ])
    use_claude(monkeypatch, note_mod, note_json)

    cli("note")

    context = (note_dir(home, only_note(home)["id"]) / "context.md").read_text(encoding="utf-8")
    assert "for f in *.py; do" in context                 # 첫 줄로 의도를 안다
    assert "report-secondline" not in context             # 나머지 줄은 뺀다
    assert "SUCCESS-OUTPUT-SHOULD-NOT-APPEAR" not in context  # 성공한 명령의 출력은 뺀다
    assert "x" * 300 not in context                       # 긴 한 줄도 자른다
    assert "FAILURE-OUTPUT-KEPT" in context               # 실패·테스트 출력은 트러블슈팅과 검증에 쓰므로 남긴다


# 자료 크기 상한 (2026-12-02 사용자 요청): 큰 세션을 다시 만들다 사용량을 다 쓰는 일을 막는다

def test_large_material_is_not_sent_without_allow_large(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    monkeypatch.setattr(note_mod, "MAX_INPUT_BYTES", 1_000)
    fake = use_claude(monkeypatch, note_mod, note_json)

    out = cli("note").output

    assert fake.calls == []                              # claude -p를 부르지 않았다
    assert "--allow-large" in out and "KB" in out, out
    assert db(home).execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 0  # 실패 재시도 대상으로 남지 않는다

    cli("note", "--allow-large")
    assert len(fake.calls) == 1 and only_note(home)["status"] == "draft"


def test_large_regeneration_keeps_existing_note(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, note_json)
    cli("note")
    before = only_note(home)
    monkeypatch.setattr(note_mod, "MAX_INPUT_BYTES", 1_000)

    out = cli("note", "--session", "afa7e60d").output

    assert len(fake.calls) == 1 and "--allow-large" in out
    assert only_note(home)["content_hash"] == before["content_hash"]


def test_sessions_says_when_empty(home):
    assert "세션이 없습니다" in cli("sessions").output
