"""Claude Code Hook 이벤트 정규화 (PRD 5장).

알 수 없는 필드는 버리지 않는다. 원본은 events.payload_json에 그대로 남고, 여기서는 턴 조립에 필요한 값만 뽑는다.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    event_name: str
    session_id: str
    turn_key: str | None          # prompt_id → turns.external_turn_id
    tool_name: str | None
    prompt: str | None            # UserPromptSubmit
    assistant_text: str | None    # Stop
    is_notification: bool = False  # 사용자 질문이 아니라 Claude Code가 보낸 알림 (직전 턴에 이어 붙인다)
    exit_code: int | None = None   # 명령 종료 코드를 알 때만 (Codex: transcript, agy: tool_response에서 읽음)
    follows_latest_turn: bool = False  # 턴 id가 없는 도구 (agy): 세션의 마지막 턴에 붙인다


# 백그라운드 작업이 끝나면 Claude Code가 이 태그로 시작하는 UserPromptSubmit을 새 prompt_id로 보낸다 (2026-11-04 실사용 확인)
NOTIFICATION_PREFIXES = ("<task-notification>",)


def normalize(payload: dict) -> Event:
    event_name = payload.get("hook_event_name")
    session_id = payload.get("session_id")
    if not isinstance(event_name, str) or not event_name:
        raise ValueError("hook_event_name 없음")
    if not isinstance(session_id, str) or not session_id:
        raise ValueError("session_id 없음")
    turn_key = payload.get("prompt_id")
    prompt = payload.get("prompt")
    is_notification = (event_name == "UserPromptSubmit" and isinstance(prompt, str)
                       and prompt.lstrip().startswith(NOTIFICATION_PREFIXES))
    return Event(
        event_name=event_name,
        session_id=session_id,
        turn_key=turn_key if isinstance(turn_key, str) and turn_key else None,
        tool_name=payload.get("tool_name"),
        prompt=prompt if event_name == "UserPromptSubmit" else None,
        assistant_text=payload.get("last_assistant_message") if event_name == "Stop" else None,
        is_notification=is_notification,
    )
