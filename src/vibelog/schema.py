"""노트 출력 스키마 (PRD 7장 "출력 JSON 필드").

`claude -p`가 이 모양의 JSON을 내고, note.check가 근거를 검사한다.
`inferred`는 VibeLog가 채우는 값이라 프롬프트에 보이는 스키마에서는 뺀다 (모델이 넣어도 검사에서 다시 계산한다).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

VERIFICATION = ("실행", "미실행", "실패")


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Claim(_Model):
    """근거가 필요한 주장. evidence_refs는 자료의 ID(E1, F2 …)."""
    evidence_refs: list[str] = Field(default_factory=list, description="근거 ID 목록 (E1, F2 …). 근거가 없으면 빈 목록")
    inferred: SkipJsonSchema[bool] = False


class Statement(Claim):
    text: str


class Change(Claim):
    file: str
    what: str = Field(description="무엇을 바꿨나")
    why: str = Field(description="왜 바꿨나")


class KeyCode(Claim):
    file: str
    code: str = Field(description="핵심 코드 발췌 (짧게)")
    explanation: str


class Decision(Claim):
    decision: str = Field(description="무엇을 하기로 했나")
    reason: str = Field(description="왜 그렇게 정했나")
    rejected: str = Field(default="", description="버린 대안 (자료에 없으면 빈 문자열)")


class Mistake(Claim):
    attempt: str = Field(description="시도한 것")
    failure: str = Field(description="무엇이 실패했나")
    resolution: str = Field(default="", description="어떻게 풀었나 (안 풀렸으면 빈 문자열)")


class CommandLog(_Model):
    """트러블슈팅 항목에 VibeLog가 붙이는 명령 기록 (마스킹 후). 모델 출력이 아니라 자료에서 채운다."""
    ref: str
    command: str
    output: str = ""


ISSUE_STATUS = ("해결", "미해결")


class Issue(Claim):
    """트러블슈팅 항목 (PRD 7장 "트러블슈팅"). 근거는 실패한 명령이다.

    status·failures·fixed는 note.check가 자료로 채운다: 실패 명령이 없는 항목은 버리고,
    마지막 실패보다 뒤에 성공한 명령이 fixed_refs에 있을 때만 "해결".
    """
    title: str = Field(description="오류 한 줄 요약 (나중에 같은 오류를 찾아볼 수 있게 오류 이름·메시지를 넣는다)")
    symptom: str = Field(description="증상: 어떤 명령이 어떤 오류로 실패했나")
    cause: str = Field(description="원인")
    resolution: str = Field(default="", description="어떻게 고쳤나 (못 고쳤으면 빈 문자열)")
    failure_refs: list[str] = Field(description="이 문제를 보여주는 실패한 명령의 근거 ID (자료의 `명령 · … 실패` 항목)")
    fixed_refs: list[str] = Field(default_factory=list,
                                  description="고친 뒤 성공한 명령의 근거 ID (자료의 `명령 · … 성공` 항목, 없으면 빈 목록)")
    status: SkipJsonSchema[Literal["해결", "미해결"]] = "미해결"
    failures: SkipJsonSchema[list[CommandLog]] = Field(default_factory=list)
    fixed: SkipJsonSchema[list[CommandLog]] = Field(default_factory=list)


class Verification(Claim):
    status: Literal["실행", "미실행", "실패"] = Field(description="실행=테스트가 돌았고 통과, 실패=돌았고 실패, 미실행=테스트 기록 없음")
    detail: str


CRITERIA = ("목표 명확성", "맥락·제약 제공", "범위 적절성", "완료 기준", "재지시 적음")
MAX_CRITERION = 20


class RubricItem(Claim):
    criterion: Literal["목표 명확성", "맥락·제약 제공", "범위 적절성", "완료 기준", "재지시 적음"]
    score: int = Field(description="0~20점")
    comment: str = Field(description="이 점수를 준 이유 (어느 질문의 어떤 표현 때문인지)")


class Improvement(Claim):
    issue: str = Field(description="질문의 문제점")
    suggestion: str = Field(description="어떻게 고쳐 쓰면 되나")


class PromptReview(_Model):
    """내 질문(프롬프트) 채점 (PRD 7장 "프롬프트 점수"). total은 note.check가 rubric에서 계산한다."""
    rubric: list[RubricItem] = Field(description="루브릭 5항목 각각 하나씩")
    strengths: list[Statement] = Field(description="잘한 점")
    improvements: list[Improvement] = Field(description="개선할 점")
    better_prompt: str = Field(description="이 작업을 다시 시킨다면 쓸 만한 예시 프롬프트 1개")
    total: SkipJsonSchema[int] = 0


class Note(_Model):
    title: str
    goal: Statement
    summary: Statement
    timeline: list[Statement] = Field(description="작업 흐름: 시간순 단계")
    changes: list[Change]
    architecture: Statement = Field(description="구조와 데이터 흐름")
    key_code: list[KeyCode]
    decisions: list[Decision] = Field(description="결정과 이유")
    mistakes: list[Mistake] = Field(description="시도와 실패")
    troubleshooting: list[Issue] = Field(default_factory=list, description="트러블슈팅: 실패한 명령으로 드러난 문제")
    verification: Verification
    next_steps: list[Statement] = Field(description="남은 일")
    prompt_review: PromptReview | None = Field(default=None, description="내 질문(프롬프트) 채점과 피드백")

    def claims(self) -> Iterator[tuple[str, Claim]]:
        """(필드 경로, 주장)을 노트 순서대로."""
        for name in ("goal", "summary"):
            yield name, getattr(self, name)
        for field in ("timeline", "changes"):
            for i, c in enumerate(getattr(self, field)):
                yield f"{field}[{i}]", c
        yield "architecture", self.architecture
        for field in ("key_code", "decisions", "mistakes", "troubleshooting"):
            for i, c in enumerate(getattr(self, field)):
                yield f"{field}[{i}]", c
        yield "verification", self.verification
        for i, c in enumerate(self.next_steps):
            yield f"next_steps[{i}]", c
        if self.prompt_review:
            for field in ("rubric", "strengths", "improvements"):
                for i, c in enumerate(getattr(self.prompt_review, field)):
                    yield f"prompt_review.{field}[{i}]", c


def prompt_schema() -> dict:
    return Note.model_json_schema()
