"""P1 인수 테스트: 노트 생성 사용량 기록 (2026-12-16 사용자 요청, PRD v1.13 7장).

테스트가 전제하는 구현 계약:
- `claude -p --output-format json` 결과를 받을 때마다 사용량 키만 골라 `tmp/note-<id>/usage.json`(JSON 목록)에 한 항목씩 쓴다.
  키: usage, modelUsage, total_cost_usd, duration_ms, duration_api_ms, num_turns, subtype, is_error, stop_reason.
- 노트 텍스트(result)와 그 밖의 키(session_id 등)는 넣지 않는다.
- 생성할 때마다 새로 쓴다. 크기 상한으로 claude -p를 부르지 않으면 지난 파일을 지운다.

claude -p 결과는 실제 출력 샘플(`tests/fixtures/claude_p/`, 2026-12-16 claude -p --model sonnet로 받음)의 result만 바꿔 쓴다.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from conftest import cli
from test_m3_note import note_dir, note_json, note_mod, only_note, t1_session, use_claude  # noqa: F401 (pytest fixture)

SAMPLE = Path(__file__).parent / "fixtures" / "claude_p" / "result_success_20261216.json"
KEYS = {"usage", "modelUsage", "total_cost_usd", "duration_ms", "duration_api_ms", "num_turns", "subtype", "is_error",
        "stop_reason"}


def real_output(result):
    """실제 claude -p 출력에서 result만 바꾼다. result: 노트 dict를 만드는 함수(prompt) 또는 문자열."""
    def out(prompt):
        envelope = json.loads(SAMPLE.read_text(encoding="utf-8"))
        text = result(prompt) if callable(result) else result
        envelope["result"] = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
        return subprocess.CompletedProcess([], 0, json.dumps(envelope, ensure_ascii=False).encode("utf-8"), b"")
    return out


def usage(home) -> list[dict]:
    return json.loads((note_dir(home, only_note(home)["id"]) / "usage.json").read_text(encoding="utf-8"))


def test_note_records_claude_usage(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, real_output(note_json))

    cli("note")

    (attempt,) = usage(home)
    assert set(attempt) == KEYS                      # result, session_id, uuid 같은 키는 없다
    assert attempt["usage"]["cache_creation_input_tokens"] == 143429
    assert attempt["modelUsage"]["claude-sonnet-5-5"]["outputTokens"] == 3
    assert attempt["total_cost_usd"] == 0.57375
    assert only_note(home)["status"] == "draft"


def test_retry_is_recorded_as_second_attempt(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, real_output("노트를 못 만들었어요"), real_output(note_json))

    cli("note")

    assert len(usage(home)) == 2
    assert only_note(home)["status"] == "draft"


def test_failed_generation_still_records_usage(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, real_output("노트를 못 만들었어요"))

    cli("note")

    assert only_note(home)["status"] == "pending"
    assert len(usage(home)) == 2                     # 1회 재시도까지 두 번 다 썼다


def test_regeneration_keeps_only_latest_run(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, real_output("노트를 못 만들었어요"), real_output(note_json))
    cli("note")
    assert len(usage(home)) == 2

    use_claude(monkeypatch, note_mod, real_output(note_json))
    cli("note", "--session", "afa7e60d")

    assert len(usage(home)) == 1


def test_skipped_large_run_removes_stale_usage(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, real_output(note_json))
    cli("note")
    path = note_dir(home, only_note(home)["id"]) / "usage.json"
    assert path.exists()
    monkeypatch.setattr(note_mod, "MAX_INPUT_BYTES", 1_000)

    out = cli("note", "--session", "afa7e60d").output

    assert "--allow-large" in out and len(fake.calls) == 1
    assert not path.exists()                         # 새 context.md와 짝이 맞지 않는 지난 사용량은 남기지 않는다
