"""P1 인수 테스트: 거절된 출력의 재시도 (2026-12-23 사용자 요청, PRD v1.14 7장).

2026-12-18 실사용에서 첫 출력은 충실했지만 JSON 문법이 깨져 거절됐고, 재시도가 짧고 채점도 없는 노트를 냈는데 통과했다.

테스트가 전제하는 구현 계약:
- JSON 문법만 깨졌으면 재시도에 자료를 다시 보내지 않고, 깨진 출력만 보내 문법을 고치게 한다.
- 그 밖의 실패(JSON 없음, 스키마 위반, prompt_review 빠짐)는 자료 전체로 다시 시키되 분량을 줄이지 말라고 한다.
- 질문이 있는 범위인데 prompt_review가 없으면 실패다.
- 거절 이유와 출력은 마스킹해 `tmp/note-<id>/rejected.json`(JSON 목록)에 남긴다. 생성할 때마다 새로 쓴다.

깨진 모양(STRAY)은 2026-12-18 실제로 거절된 출력에서 가져왔다.
"""

from __future__ import annotations

import json

from conftest import cli
from test_m3_note import body, note_dir, note_json, note_mod, only_note, t1_session, use_claude  # noqa: F401

STRAY = ',"timeline":null,"timeline_placeholder":null,"timeline_note":null,"timeline_end":null}'
TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def broken(note: dict) -> str:
    """timeline 항목마다 뒤에 쓸모없는 조각이 붙은 출력."""
    text = json.dumps(note, ensure_ascii=False, separators=(",", ":"))
    head, rest = text.split('"timeline":[', 1)
    items, tail = rest.split('],"changes"', 1)
    return head + '"timeline":[' + items.replace("]}", "]}" + STRAY) + '],"changes"' + tail


def no_review(prompt: str) -> dict:
    note = note_json(prompt)
    del note["prompt_review"]
    return note


def rejected(home) -> list[dict]:
    return json.loads((note_dir(home, only_note(home)["id"]) / "rejected.json").read_text(encoding="utf-8"))


def test_broken_json_is_repaired_from_output_only(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    made = {}

    def first(prompt):
        made.update(note_json(prompt))
        return broken(made)

    fake = use_claude(monkeypatch, note_mod, first, lambda p: made)
    cli("note")

    assert len(fake.calls) == 2
    repair = fake.calls[1]["prompt"]
    assert "timeline_placeholder" in repair and made["summary"]["text"] in repair   # 깨진 출력이 들어 있다
    context = (note_dir(home, only_note(home)["id"]) / "context.md").read_text(encoding="utf-8")
    assert context not in repair and "[E1] 질문" not in repair                       # 자료는 다시 보내지 않는다
    assert only_note(home)["status"] == "draft"
    assert len(body(home)["note"]["timeline"]) == 2
    (item,) = rejected(home)
    assert "delimiter" in item["error"] and "timeline_placeholder" in item["output"]


def test_missing_prompt_review_is_retried_with_full_material(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, no_review, note_json)
    cli("note")

    assert len(fake.calls) == 2
    retry = fake.calls[1]["prompt"]
    assert "[E1] 질문" in retry and "prompt_review" in retry.split("이전 출력이")[1] and "줄이지" in retry
    assert only_note(home)["status"] == "draft"
    assert body(home)["note"]["prompt_review"]["total"] == 75


def test_missing_prompt_review_twice_leaves_note_pending(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, no_review)
    cli("note")

    assert len(fake.calls) == 2
    row = only_note(home)
    assert row["status"] == "pending" and "prompt_review" in row["error"]
    assert len(rejected(home)) == 2


def test_rejected_output_is_masked_on_disk_and_in_repair(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, lambda p: broken(note_json(p, title=f"토큰 {TOKEN}")), "못 고쳤어요")
    cli("note")

    assert TOKEN not in (note_dir(home, only_note(home)["id"]) / "rejected.json").read_text(encoding="utf-8")
    assert TOKEN not in fake.calls[1]["prompt"]


def test_successful_regeneration_removes_old_rejected_file(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, "노트를 못 만들었어요", note_json)
    cli("note")
    assert len(rejected(home)) == 1

    use_claude(monkeypatch, note_mod, note_json)
    cli("note", "--session", "afa7e60d")
    assert not (note_dir(home, only_note(home)["id"]) / "rejected.json").exists()
