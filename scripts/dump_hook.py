"""M0 임시 Hook: Claude Code / Codex CLI Hook stdin을 그대로 fixture JSON으로 저장한다.

- 표준 라이브러리만 사용
- 어떤 오류가 나도 exit 0, stdout 출력 없음
- 사용법: dump_hook.py [--provider claude|codex]  (기본 claude)
- 저장 위치: <repo>/tests/fixtures/<provider>/<event>_<tool|none>_<시각>.json
- 오류는 같은 폴더의 _errors.log에만 남긴다
- M0 완료 후 Hook 등록은 해제했다. fixture를 다시 모을 때만 Hook에 임시로 등록한다
- Codex는 Hook을 PowerShell로 실행하므로 명령에 따옴표를 쓰지 않는다
"""

import datetime
import json
import os
import re
import sys
import traceback
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
PROVIDERS = ("claude", "codex")


def _provider(argv: list[str]) -> str:
    # 알 수 없는 값이면 섞이지 않도록 "unknown" 폴더로 보낸다
    if "--provider" in argv:
        i = argv.index("--provider")
        value = argv[i + 1] if i + 1 < len(argv) else ""
        return value if value in PROVIDERS else "unknown"
    return "claude"


OUT_DIR = FIXTURES / _provider(sys.argv[1:])


def _safe(name: str) -> str:
    # 파일명에 쓸 수 없는 문자를 '-'로 바꾼다 (MCP 도구명 등 대비)
    return re.sub(r"[^A-Za-z0-9_.-]", "-", name) or "none"


def main() -> None:
    raw = sys.stdin.buffer.read()
    text = raw.decode("utf-8", errors="replace")

    try:
        data = json.loads(text)
        event = data.get("hook_event_name") or "unknown"
        tool = data.get("tool_name") or "none"
        body = json.dumps(data, ensure_ascii=False, indent=2)
    except Exception:
        # JSON이 아니면 원문을 그대로 보존한다
        event, tool = "unparsed", "none"
        body = json.dumps({"_raw_stdin": text}, ensure_ascii=False, indent=2)

    ts = datetime.datetime.now().strftime("%Y%m%dT%H%M%S_%f")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    final = OUT_DIR / f"{_safe(str(event))}_{_safe(str(tool))}_{ts}.json"
    tmp = final.with_suffix(".json.tmp")
    tmp.write_text(body + "\n", encoding="utf-8")
    os.replace(tmp, final)


if __name__ == "__main__":
    try:
        if os.environ.get("VIBELOG_DISABLE") != "1":
            main()
    except BaseException:
        try:
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            with open(OUT_DIR / "_errors.log", "a", encoding="utf-8") as f:
                f.write(datetime.datetime.now().isoformat() + "\n")
                f.write(traceback.format_exc() + "\n")
        except BaseException:
            pass
    os._exit(0)
