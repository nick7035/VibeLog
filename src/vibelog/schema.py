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


class Verification(Claim):
    status: Literal["실행", "미실행", "실패"] = Field(description="실행=테스트가 돌았고 통과, 실패=돌았고 실패, 미실행=테스트 기록 없음")
    detail: str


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
    verification: Verification
    next_steps: list[Statement] = Field(description="남은 일")

    def claims(self) -> Iterator[tuple[str, Claim]]:
        """(필드 경로, 주장)을 노트 순서대로."""
        for name in ("goal", "summary"):
            yield name, getattr(self, name)
        for field in ("timeline", "changes"):
            for i, c in enumerate(getattr(self, field)):
                yield f"{field}[{i}]", c
        yield "architecture", self.architecture
        for field in ("key_code", "decisions", "mistakes"):
            for i, c in enumerate(getattr(self, field)):
                yield f"{field}[{i}]", c
        yield "verification", self.verification
        for i, c in enumerate(self.next_steps):
            yield f"next_steps[{i}]", c


def prompt_schema() -> dict:
    return Note.model_json_schema()
