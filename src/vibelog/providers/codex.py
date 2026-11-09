"""Codex CLI Hook 이벤트 정규화 (PRD 5장 Codex 열).

- 턴 식별: `turn_id` → turns.external_turn_id. SessionStart·SessionEnd에는 없다.
- 파일 수정 도구 입력이 Hook에 없어 변경 근거는 Git diff뿐이다 → 귀속은 correlated (ingest._attribute_turn).
- PostToolUse에 종료 코드가 없고 0.167.0부터는 실패해도 출력이 그대로 온다. 종료 코드는 `transcript_path` JSONL의
  `item.type: "CommandExecution"` 항목(`id` = Hook의 `tool_use_id`)에서 읽는다. 못 읽으면 None (모름).

transcript에서는 종료 코드 숫자만 꺼낸다. 다른 내용(시스템 프롬프트, 계정 정보, 명령 출력)은 DB에 넣지 않는다.
"""

from __future__ import annotations

import json
import os

from vibelog.providers.claude import Event

# transcript 경로 → (읽은 바이트 위치, {tool_use_id: 종료 코드}). 워커가 1분마다 새로 뜨므로 한 번 실행 동안만 쓰인다
_results: dict[str, tuple[int, dict[str, int]]] = {}
_MARK = b'"CommandExecution"'


def normalize(payload: dict) -> Event:
    event_name = payload.get("hook_event_name")
    session_id = payload.get("session_id")
    if not isinstance(event_name, str) or not event_name:
        raise ValueError("hook_event_name 없음")
    if not isinstance(session_id, str) or not session_id:
        raise ValueError("session_id 없음")
    turn_key = payload.get("turn_id")
    exit_code = None
    if event_name == "PostToolUse" and isinstance(payload.get("tool_use_id"), str):
        exit_code = command_exit_code(payload.get("transcript_path"), payload["tool_use_id"])
    return Event(
        event_name=event_name,
        session_id=session_id,
        turn_key=turn_key if isinstance(turn_key, str) and turn_key else None,
        tool_name=payload.get("tool_name"),
        prompt=payload.get("prompt") if event_name == "UserPromptSubmit" else None,
        assistant_text=payload.get("last_assistant_message") if event_name == "Stop" else None,
        exit_code=exit_code,
    )


def command_exit_code(transcript_path, tool_use_id: str) -> int | None:
    """transcript에서 그 명령의 종료 코드. 파일이 없거나 항목이 아직 없으면 None.

    transcript는 계속 자라므로 지난번에 읽은 위치부터 이어 읽는다. 마지막 줄이 쓰이는 중이면 다음에 다시 읽는다.
    """
    if not isinstance(transcript_path, str) or not transcript_path:
        return None
    offset, found = _results.get(transcript_path, (0, {}))
    if tool_use_id not in found:
        try:
            with open(transcript_path, "rb") as f:
                if os.fstat(f.fileno()).st_size < offset:  # 파일이 바뀜 (다시 씀)
                    offset, found = 0, {}
                f.seek(offset)
                data = f.read()
        except OSError:
            return None
        complete = data[: data.rfind(b"\n") + 1]
        for line in complete.splitlines():
            if _MARK in line:
                _read_item(line, found)
        _results[transcript_path] = (offset + len(complete), found)
    return found.get(tool_use_id)


def _read_item(line: bytes, found: dict[str, int]) -> None:
    try:
        item = json.loads(line.decode("utf-8"))["payload"]["item"]
    except (ValueError, KeyError, TypeError):
        return
    if not isinstance(item, dict) or item.get("type") != "CommandExecution" or not isinstance(item.get("id"), str):
        return
    code = item.get("exit_code")
    if isinstance(code, bool) or not isinstance(code, int):
        # 종료 코드가 없으면 status로만 판단한다 (failed = 실패, completed = 성공)
        code = {"failed": 1, "completed": 0}.get(item.get("status"))
    if code is not None:
        found[item["id"]] = code
