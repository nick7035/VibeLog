"""PRD v1.3 인수 테스트: 노트의 프롬프트 점수 (PRD 7장 "프롬프트 점수", 12장).

- 총점은 VibeLog가 계산한다: 루브릭 5항목 점수를 0~20으로 자르고 더한다. 빠진 항목은 0점. 모델이 준 총점은 무시한다.
- 루브릭 항목·개선할 점·잘한 점도 근거 검사를 받는다 (근거 없으면 "추론").
- prompt_review가 없는 예전 노트(body_json)도 그대로 다시 그려진다.
"""

from __future__ import annotations

import json

from conftest import cli, db
from test_m3_note import body, ids, markdown, note_json, note_mod, only_note, t1_session, use_claude  # noqa: F401

CRITERIA = ["목표 명확성", "맥락·제약 제공", "범위 적절성", "완료 기준", "재지시 적음"]


def review(prompt: str, **overrides) -> dict:
    question = ids(prompt, r"\[(E\d+)\] 질문")[0]
    data = {
        "total": 100,  # 모델이 지어낸 총점: 무시돼야 한다
        "rubric": [
            {"criterion": "목표 명확성", "score": 18, "comment": "옮길 위치가 분명했다", "evidence_refs": [question]},
            {"criterion": "맥락·제약 제공", "score": 25, "comment": "범위를 넘는 점수", "evidence_refs": [question]},
            {"criterion": "범위 적절성", "score": -3, "comment": "음수 점수", "evidence_refs": [question]},
            {"criterion": "완료 기준", "score": 10, "comment": "근거 없는 평가", "evidence_refs": []},
            # "재지시 적음"은 빠짐 → 0점
        ],
        "strengths": [{"text": "한 번에 한 가지를 요청했다", "evidence_refs": [question]}],
        "improvements": [
            {"issue": "완료 기준이 없었다", "suggestion": "끝났다고 볼 조건을 적는다", "evidence_refs": [question]},
            {"issue": "근거 없는 지적", "suggestion": "아무거나", "evidence_refs": ["E999"]},
        ],
        "better_prompt": "PRD.md를 docs/로 옮기고 CLAUDE.md 경로를 고쳐줘. 끝나면 git status로 확인해줘.",
    }
    data.update(overrides)
    return data


def test_prompt_review_total_is_computed_and_claims_checked(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, lambda p: note_json(p, prompt_review=review(p)))
    cli("note")

    pr = body(home)["note"]["prompt_review"]
    scores = {r["criterion"]: r["score"] for r in pr["rubric"]}
    assert scores == {"목표 명확성": 18, "맥락·제약 제공": 20, "범위 적절성": 0, "완료 기준": 10, "재지시 적음": 0}
    assert [r["criterion"] for r in pr["rubric"]] == CRITERIA
    assert pr["total"] == 48
    inferred = {r["criterion"]: r["inferred"] for r in pr["rubric"]}
    assert inferred["목표 명확성"] is False and inferred["완료 기준"] is True and inferred["재지시 적음"] is True
    assert [i["inferred"] for i in pr["improvements"]] == [False, True]

    md = markdown(home, only_note(home)["id"])
    section = md.split("### 프롬프트 점수")[1].split("### 근거 목록")[0]
    assert "**48 / 100**" in section
    assert "목표 명확성" in section and "18/20" in section
    assert "끝났다고 볼 조건을 적는다" in section
    assert section.split("근거 없는 지적")[1].splitlines()[0].count("(추론)") == 1
    assert "git status로 확인해줘" in section
    assert "100 / 100" not in section


def test_prompt_review_is_requested_in_prompt(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, lambda p: note_json(p, prompt_review=review(p)))
    cli("note")
    prompt = fake.calls[0]["prompt"]
    assert "prompt_review" in prompt
    for criterion in CRITERIA:
        assert criterion in prompt


def test_missing_prompt_review_renders_without_score(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)
    cli("note")
    md = markdown(home, only_note(home)["id"])
    assert "### 프롬프트 점수" in md
    assert "채점 없음" in md.split("### 프롬프트 점수")[1].split("###")[0]


def test_old_note_without_prompt_review_rerenders(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, lambda p: note_json(p, prompt_review=review(p)))
    cli("note")
    row = only_note(home)
    data = json.loads(row["body_json"])
    del data["note"]["prompt_review"]
    conn = db(home)
    conn.execute("UPDATE notes SET body_json = ? WHERE id = ?", (json.dumps(data, ensure_ascii=False), row["id"]))
    conn.commit()
    stored = conn.execute("SELECT * FROM notes WHERE id = ?", (row["id"],)).fetchone()
    md = note_mod.render_stored(stored, "proj")
    assert "### 요약" in md and "채점 없음" in md


def test_parse_ignores_text_after_json_object(home, tmp_path, monkeypatch, note_mod):
    """모델이 JSON 뒤에 중괄호가 들어간 설명을 붙여도 재시도 없이 첫 객체를 읽는다 ("Extra data" 실패)."""
    t1_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod,
                      lambda p: json.dumps(note_json(p), ensure_ascii=False) + "\n\n참고: {설명} 끝 {}")
    cli("note")
    assert len(fake.calls) == 1
    assert only_note(home)["status"] == "draft"
