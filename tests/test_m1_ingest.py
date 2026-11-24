"""M1 인수 테스트: 스풀 → ingest → SQLite (PRD 12장 중 수집·세션·턴 범위 항목)."""

from __future__ import annotations

from conftest import (cli, db, ingest, load_fixture, make_repo, run_hook, run_hooks,
                      session_fixtures)

UPS = "UserPromptSubmit_none_20261104T161231_446069.json"


# PRD 12: 같은 Hook 이벤트를 3번 스풀에 넣어도 DB에는 1건만 저장된다.

def test_same_event_three_times_stored_once(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    payload = load_fixture(UPS, cwd=str(proj))

    for _ in range(3):
        assert run_hook(payload).returncode == 0
    ingest()
    # 다른 ingest 실행에 같은 이벤트가 또 들어와도 마찬가지
    run_hook(payload)
    ingest()

    with db(home) as conn:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        # UserPromptSubmit 중복이 턴을 늘리지도 않는다
        assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1


# PRD 12: Stop은 턴 완료로, SessionEnd는 세션 종료로 처리된다.

def test_stop_completes_turn_and_session_end_ends_session(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    # 실제 세션 284662ec: SessionStart → UserPromptSubmit → Stop → SessionEnd
    start, prompt, stop, end = session_fixtures("284662ec")
    ups = load_fixture(prompt)
    stp = load_fixture(stop)

    run_hooks([start, prompt], cwd=proj)
    ingest()
    with db(home) as conn:
        turn = conn.execute("SELECT * FROM turns").fetchone()
        assert turn["status"] == "open"
        assert turn["ordinal"] == 1
        assert turn["external_turn_id"] == ups["prompt_id"]
        assert turn["prompt_text"] == ups["prompt"]

    run_hooks([stop], cwd=proj)
    ingest()
    with db(home) as conn:
        turn = conn.execute("SELECT * FROM turns").fetchone()
        session = conn.execute("SELECT * FROM sessions").fetchone()
        assert turn["status"] == "completed"
        assert turn["assistant_text"] == stp["last_assistant_message"]
        # Stop은 세션을 끝내지 않는다
        assert session["status"] == "active"
        assert session["ended_at"] is None

    run_hooks([end], cwd=proj)
    ingest()
    with db(home) as conn:
        session = conn.execute("SELECT * FROM sessions").fetchone()
        assert session["status"] == "ended"
        assert session["ended_at"] is not None
        assert session["provider"] == "claude"
        assert session["external_session_id"] == ups["session_id"]
        # SessionEnd의 prompt_id는 새 턴이 아니다
        assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1


# PRD 12: 종료된 세션을 --resume으로 이어하면 새 세션이 아니라 기존 세션이 다시 열리고, 턴 번호가 이어진다.

def test_resume_reopens_session_and_continues_ordinals(home, tmp_path):
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    # 실제 세션 afa7e60d: 3턴 → SessionEnd → (다른 세션 f58110fd에서 /resume) → SessionStart(resume) → 2턴 → SessionEnd
    before = session_fixtures("afa7e60d", start="20261104T155824_325090", end="20261104T160123_464371")
    other = session_fixtures("f58110fd")
    after = session_fixtures("afa7e60d", start="20261104T160320_002120", end="20261104T161434_173795")
    sid = load_fixture(before[0])["session_id"]

    run_hooks(before, cwd=proj)
    ingest()
    with db(home) as conn:
        s = conn.execute("SELECT * FROM sessions WHERE external_session_id = ?", (sid,)).fetchone()
        assert s["status"] == "ended"
        assert s["ended_at"] is not None
        assert [r[0] for r in conn.execute(
            "SELECT ordinal FROM turns WHERE session_id = ? ORDER BY ordinal", (s["id"],))] == [1, 2, 3]
    original_id = s["id"]

    run_hooks(other, cwd=proj)
    run_hooks(after[:2], cwd=proj)  # SessionStart(resume), UserPromptSubmit
    ingest()
    with db(home) as conn:
        rows = conn.execute("SELECT * FROM sessions WHERE external_session_id = ?", (sid,)).fetchall()
        assert len(rows) == 1
        assert rows[0]["id"] == original_id
        assert rows[0]["status"] == "active"
        assert rows[0]["ended_at"] is None

    run_hooks(after[2:], cwd=proj)
    ingest()
    expected_prompt_ids = []
    for name in before + after:
        p = load_fixture(name)
        if p["hook_event_name"] == "UserPromptSubmit":
            expected_prompt_ids.append(p["prompt_id"])
    with db(home) as conn:
        turns = conn.execute(
            "SELECT ordinal, external_turn_id, status FROM turns WHERE session_id = ? ORDER BY ordinal",
            (original_id,)).fetchall()
        assert [t["ordinal"] for t in turns] == [1, 2, 3, 4, 5]
        assert [t["external_turn_id"] for t in turns] == expected_prompt_ids
        assert all(t["status"] == "completed" for t in turns)
        assert conn.execute("SELECT status FROM sessions WHERE id = ?", (original_id,)).fetchone()[0] == "ended"
        # /resume을 친 쪽 세션(f58110fd)은 별개 세션으로 남는다
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 2


# M1 실사용(2026-11-04)에서 발견: fixture는 실제 세션 2fe0d3c5에서 DB에 쌓인 이벤트를 옮긴 것.

def test_prompt_sent_mid_turn_stays_in_same_turn(home, tmp_path):
    """작업 중에 보낸 메시지는 같은 prompt_id로 온다. 새 턴이 아니고, 질문 텍스트는 둘 다 남는다."""
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    first, second = session_fixtures("2fe0d3c5", start="20261104T170613", end="20261104T170651")
    assert load_fixture(first)["prompt_id"] == load_fixture(second)["prompt_id"]

    run_hooks([first, second], cwd=proj)
    ingest()

    with db(home) as conn:
        turns = conn.execute("SELECT * FROM turns").fetchall()
    assert len(turns) == 1
    text = turns[0]["prompt_text"]
    assert load_fixture(first)["prompt"] in text and load_fixture(second)["prompt"] in text
    assert text.index(load_fixture(first)["prompt"]) < text.index(load_fixture(second)["prompt"])


def test_task_notification_continues_previous_turn(home, tmp_path):
    """백그라운드 작업 완료 알림은 새 prompt_id로 오지만 사용자 질문이 아니다. 직전 턴에 이어 붙인다."""
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    names = session_fixtures("2fe0d3c5", start="20261104T170327", end="20261104T170417")
    ups, stop1, notice, read, stop2 = names
    assert load_fixture(notice)["prompt"].startswith("<task-notification>")

    run_hooks(names, cwd=proj)
    ingest()

    with db(home) as conn:
        turns = conn.execute("SELECT * FROM turns").fetchall()
        orphans = conn.execute("SELECT COUNT(*) FROM events WHERE turn_id IS NULL").fetchone()[0]
    assert len(turns) == 1
    turn = turns[0]
    assert turn["ordinal"] == 1
    assert turn["status"] == "completed"
    assert turn["prompt_text"] == load_fixture(ups)["prompt"]
    answer1, answer2 = load_fixture(stop1)["last_assistant_message"], load_fixture(stop2)["last_assistant_message"]
    assert answer1 in turn["assistant_text"] and answer2 in turn["assistant_text"]
    assert turn["assistant_text"].index(answer1) < turn["assistant_text"].index(answer2)
    assert orphans == 0  # 알림 뒤의 도구 실행·Stop도 같은 턴에 붙는다


# M1 실사용(2026-11-05)에서 발견: fixture는 실제 세션 9625fe24(sample-game)에서 DB에 쌓인 이벤트를 옮긴 것.
# 작업 중에 보낸 메시지의 UserPromptSubmit은 직전 prompt_id로 오고, 그 뒤 도구 실행·Stop은
# UserPromptSubmit 없이 새 prompt_id로 온다 (transcript의 promptId로 확인).

def test_events_after_mid_turn_prompt_join_same_turn(home, tmp_path):
    """작업 중 메시지가 여러 번 와도 한 턴이다. 새 prompt_id로 온 도구 실행·Stop도 그 턴에 붙고, Stop이 턴을 끝낸다."""
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    names = session_fixtures("9625fe24", start="20261105T085023", end="20261105T085312_999999")
    assert len(names) == 8
    prompts = [load_fixture(n)["prompt"] for n in names if n.startswith("UserPromptSubmit")]
    stop = load_fixture(names[-1])
    assert stop["hook_event_name"] == "Stop"
    ups_keys = {load_fixture(n)["prompt_id"] for n in names if n.startswith("UserPromptSubmit")}
    assert stop["prompt_id"] not in ups_keys  # Stop의 prompt_id로 온 UserPromptSubmit이 없다

    run_hooks(names, cwd=proj)
    ingest()

    with db(home) as conn:
        turns = conn.execute("SELECT * FROM turns").fetchall()
        orphans = conn.execute("SELECT COUNT(*) FROM events WHERE turn_id IS NULL").fetchone()[0]
    assert len(turns) == 1
    turn = turns[0]
    assert turn["status"] == "completed"
    assert turn["assistant_text"] == stop["last_assistant_message"]
    positions = [turn["prompt_text"].index(p) for p in prompts]
    assert positions == sorted(positions)
    assert orphans == 0


def test_tool_failure_after_mid_turn_prompt_joins_turn(home, tmp_path):
    """PostToolUseFailure도 새 prompt_id로 오면 같은 턴에 붙는다."""
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    names = session_fixtures("9625fe24", start="20261105T091102", end="20261105T091557_999999")
    assert [n.split("_")[0] for n in names] == ["UserPromptSubmit", "UserPromptSubmit", "PostToolUse",
                                                 "PostToolUse", "PostToolUseFailure", "Stop"]

    run_hooks(names, cwd=proj)
    ingest()

    with db(home) as conn:
        turns = conn.execute("SELECT * FROM turns").fetchall()
        failure = conn.execute("SELECT turn_id FROM events WHERE event_name = 'PostToolUseFailure'").fetchone()
        orphans = conn.execute("SELECT COUNT(*) FROM events WHERE turn_id IS NULL").fetchone()[0]
    assert len(turns) == 1
    assert turns[0]["status"] == "completed"
    assert failure["turn_id"] == turns[0]["id"]
    assert orphans == 0


def test_session_end_with_unknown_prompt_id_does_not_join_turn(home, tmp_path):
    """새 prompt_id로 붙이는 규칙은 턴 안의 이벤트(도구·Stop)에만 쓴다. SessionEnd는 세션만 끝낸다."""
    proj = make_repo(tmp_path / "proj")
    cli("add", str(proj))
    names = session_fixtures("9625fe24", start="20261105T085023", end="20261105T085312_999999")
    end = load_fixture("SessionEnd_none_20261104T160123_464371.json", cwd=str(proj),
                       session_id=load_fixture(names[0])["session_id"], prompt_id="unknown-prompt-id")

    run_hooks(names, cwd=proj)
    run_hook(end)
    ingest()

    with db(home) as conn:
        row = conn.execute("SELECT turn_id FROM events WHERE event_name = 'SessionEnd'").fetchone()
        session = conn.execute("SELECT status FROM sessions").fetchone()
    assert row["turn_id"] is None
    assert session["status"] == "ended"
