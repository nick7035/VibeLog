"""Antigravity CLI(agy) Hook 이벤트 정규화 (PRD 5장 "Antigravity CLI", v1.11).

hook.py가 스풀에 쓰기 전에 Claude 형식으로 바꿔 둔다 (hook.from_agy). 여기서는 agy만의 차이만 다룬다.

- 턴 식별: agy에는 턴 id가 없다. UserPromptSubmit(첫 PreInvocation)과, transcript를 읽은 Stop이 prompt_id("step-N")를
  갖는다. 그 밖의 이벤트(도구 실행, transcript를 못 읽은 Stop)는 세션의 마지막 턴에 붙인다 (Event.follows_latest_turn).
- 명령 종료 코드: 실패해도 `error`가 비어 있고, tool_response(`result`)의 `Command exited with code N.`에만 있다.
  없으면(백그라운드로 넘어간 명령 등) None (모름).
"""

from __future__ import annotations

import re

from vibelog.providers.claude import Event

_EXIT = re.compile(r"^Command exited with code (-?\d+)\.", re.M)
TURN_EVENTS = ("PostToolUse", "PostToolUseFailure", "Stop")


def normalize(payload: dict) -> Event:
    event_name = payload.get("hook_event_name")
    session_id = payload.get("session_id")
    if not isinstance(event_name, str) or not event_name:
        raise ValueError("hook_event_name 없음")
    if not isinstance(session_id, str) or not session_id:
        raise ValueError("session_id 없음")
    turn_key = payload.get("prompt_id") if event_name in ("UserPromptSubmit", "Stop") else None
    return Event(
        event_name=event_name,
        session_id=session_id,
        turn_key=turn_key if isinstance(turn_key, str) and turn_key else None,
        tool_name=payload.get("tool_name"),
        prompt=payload.get("prompt") if event_name == "UserPromptSubmit" else None,
        assistant_text=payload.get("last_assistant_message") if event_name == "Stop" else None,
        exit_code=command_exit_code(payload) if event_name == "PostToolUse" else None,
        follows_latest_turn=event_name in TURN_EVENTS,
    )


def command_exit_code(payload: dict) -> int | None:
    if payload.get("tool_name") != "Bash" or not isinstance(payload.get("tool_response"), str):
        return None
    match = _EXIT.search(payload["tool_response"])
    return int(match.group(1)) if match else None
