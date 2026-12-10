"""P1 인수 테스트: 노트 뒤에 늘어난 턴 (2026-12-10 사용자 요청, PRD v1.12 7장).

노트를 만든 뒤 같은 세션에서 대화를 이어가면 노트를 다시 만들어야 하는지 알 수 있어야 한다.

테스트가 전제하는 구현 계약:
- 세션 노트의 scope_json.turn_ids는 생성에 성공할 때 자료에 넣은 턴이다.
- `vibelog sessions`의 노트 칸: 그 세션에 turn_ids에 없는 턴이 있으면 `<상태> +<새 턴 수>`,
  그 턴들에 AI 파일 변경(user 귀속 제외)이 있으면 뒤에 ` (변경 <수>)`. 새 턴이 없으면 상태만.
- 자동으로 다시 만들지 않는다 (기본 `vibelog note`는 노트가 있는 세션을 건너뛴다).

세션은 실제 Hook fixture(세션 3eb89d5e의 연속된 두 턴, 종료 이벤트 없음 = 진행 중)로 만든다. 실제 `claude -p`는 호출하지 않는다.
"""

from __future__ import annotations

import json

from conftest import cli, db, ingest
from test_m2_snapshot import A1_STOP, A1_UPS, A2_STOP, A2_UPS, hook, repo_with_prd, write
from test_m3_note import note_json, note_mod, only_note, session_line, use_claude  # noqa: F401 (pytest fixture)

SESSION = "3eb89d5e"


def first_turn(tmp_path):
    """턴 1: AI가 파일 하나를 만든다."""
    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    hook(A1_UPS, proj)
    write(proj / "ai_first.py", "A = 1\n")
    hook(A1_STOP, proj)
    return proj


def second_turn(proj, change: bool):
    hook(A2_UPS, proj)
    if change:
        write(proj / "ai_second.py", "B = 2\n")
        write(proj / "ai_third.py", "C = 3\n")
    hook(A2_STOP, proj)


def note_cell(session: str = SESSION) -> str:
    ingest()  # sessions는 DB만 읽는다 (스풀은 1분마다 도는 워커가 비운다)
    line = session_line(cli("sessions").output, session)
    return line.split("Claude*", 1)[1].strip()  # 도구 칸 뒤 = 노트 칸 + 제목


def test_new_turn_with_changes_is_shown_in_sessions(home, tmp_path, monkeypatch, note_mod):
    proj = first_turn(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)
    cli("note", "--session", SESSION)
    assert note_cell().startswith("draft ") and "+" not in note_cell()  # 노트 직후에는 새 턴 없음

    second_turn(proj, change=True)

    cell = note_cell()
    assert cell.startswith("draft +1 (변경 2)"), cell  # 진행 중인 세션(Claude*)도 표시


def test_question_only_turn_is_counted_without_change_count(home, tmp_path, monkeypatch, note_mod):
    proj = first_turn(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)
    cli("note", "--session", SESSION)

    second_turn(proj, change=False)

    cell = note_cell()
    assert cell.startswith("draft +1 "), cell
    assert "변경" not in cell, cell


def test_regenerating_clears_new_turn_mark(home, tmp_path, monkeypatch, note_mod):
    proj = first_turn(tmp_path)
    fake = use_claude(monkeypatch, note_mod, note_json)
    cli("note", "--session", SESSION)
    second_turn(proj, change=True)

    cli("note")  # 기본 note는 자동으로 다시 만들지 않는다
    assert len(fake.calls) == 1
    assert "+1" in note_cell()

    cli("note", "--session", SESSION)

    assert len(fake.calls) == 2
    assert "+" not in note_cell()
    with db(home) as conn:
        turns = [r[0] for r in conn.execute("SELECT id FROM turns ORDER BY ordinal")]
    assert json.loads(only_note(home)["scope_json"])["turn_ids"] == turns


def test_turns_added_while_pending_are_not_counted_after_success(home, tmp_path, monkeypatch, note_mod):
    """생성 실패로 대기하는 사이 턴이 늘어도, 다음 실행의 재시도는 세션의 모든 턴으로 만든다.
    그때 저장된 turn_ids가 노트 행을 만들 때의 턴에 머물면 이미 노트에 들어간 턴을 새 턴으로 잘못 센다."""
    proj = first_turn(tmp_path)
    fake = use_claude(monkeypatch, note_mod, "노트를 못 만들었어요")
    cli("note", "--session", SESSION)
    assert only_note(home)["status"] == "pending"

    second_turn(proj, change=True)
    fake.outputs = [note_json]
    cli("note")  # 대기 노트 재시도

    row = only_note(home)
    assert row["status"] == "draft"
    assert len(json.loads(row["scope_json"])["turn_ids"]) == 2
    cell = note_cell()
    assert cell.startswith("draft ") and "+" not in cell, cell
