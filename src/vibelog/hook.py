"""VibeLog Hook 진입점: stdin JSON → 등록 확인 → 마스킹 → 스풀 (PRD 5장).

사용법: python hook.py [--provider claude|codex|agy]   (기본 claude)

규칙 (CLAUDE.md 절대 규칙):
- 표준 라이브러리만 import한다. 패키지 내부 모듈도 import하지 않는다 (스크립트로 직접 실행됨).
- 어떤 예외가 나도 exit 0, stdout 출력 없음. 오류는 spool/_errors.log에만 남긴다.
- DB·네트워크·LLM 접근 없음. VIBELOG_DISABLE=1이면 즉시 종료.
- 미등록·일시정지 프로젝트의 이벤트는 버린다.

등록 정보는 DB 대신 `%LOCALAPPDATA%\\VibeLog\\projects.json`을 읽는다 (`vibelog add/pause`가 쓴다):
    {"version": 1, "projects": [{"id": "<ULID>", "root_path": "C:\\\\...", "capture_enabled": true,
                                 "snapshot_enabled": true}]}

스풀 기록 형식 (`spool/<provider>/<ULID>.json`):
    {"v": 1, "id": "<ULID>", "provider": "claude", "project_id": "<ULID>",
     "received_at": "<UTC ISO8601>", "payload": {<마스킹된 Hook 입력>},
     "snapshot": {"tree": "<sha>", "ms": n} | {"skipped": "not_git" | "disabled" | "timeout" | "error", ...}}

agy(Antigravity CLI)의 입력은 마스킹 전에 Claude 형식으로 바꾼다 (from_agy, PRD 5장 "Antigravity CLI").

`snapshot`은 UserPromptSubmit·Stop에만 있다 (PRD 5장 규칙 4). payload 밖에 두어 중복 제거 지문에 영향을 주지 않는다.
스냅샷 코드는 같은 폴더의 snapshot.py(표준 라이브러리만 사용)를 그 두 이벤트에서만 import한다.
"""

import fnmatch
import json
import math
import os
import re
import secrets
import sys
import time

MAX_FIELD_CHARS = 1_000_000  # "1MB를 넘는 필드는 잘라낸다" (문자 수 기준)
PROVIDERS = ("claude", "codex", "agy")
REDACTED = "[REDACTED]"
EXCLUDED = "[EXCLUDED]"
SNAPSHOT_EVENTS = ("UserPromptSubmit", "Stop")  # snapshot.SNAPSHOT_EVENTS와 같게 둔다 (다른 이벤트에서는 import하지 않으려고)

# 식별·라우팅에 쓰는 필드는 마스킹하지 않는다 (ID가 바뀌면 중복 제거·턴 조립이 깨진다)
STRUCTURAL_KEYS = frozenset({
    "session_id", "transcript_path", "cwd", "prompt_id", "turn_id", "tool_use_id",
    "hook_event_name", "tool_name", "scratchpad_dir", "permission_mode", "source", "reason", "model",
})

# 파일 경로가 들어 있는 tool_input 키
PATH_KEYS = ("file_path", "notebook_path", "path")

# PRD 10장 기본 제외 경로
EXCLUDED_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "dist", "build", ".next", "__pycache__"})
EXCLUDED_NAMES = (".env*", "*.pem", "*.key", "*.pfx", "id_rsa*", "*.sqlite", "secrets.*")

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}", re.A),                                 # Anthropic
    re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{20,}", re.A),           # OpenAI
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", re.A),                                # AWS access key id
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b", re.A),                                   # GCP API key
    re.compile(r"\bya29\.[0-9A-Za-z_\-]{20,}", re.A),                                  # GCP OAuth token
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b", re.A),                 # GitHub
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b", re.A),
    re.compile(r"\b(?:secret|ntn)_[A-Za-z0-9]{40,}\b", re.A),                          # Notion
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]*", re.A),  # JWT
    re.compile(r"(?i)(?<=\bbearer )[A-Za-z0-9\-._~+/]{16,}=*", re.A),                  # Authorization: Bearer ...
    re.compile(r"(?<=://)[^\s:/@'\"]+:[^\s/@'\"]+(?=@)"),                      # scheme://user:pass@host
]
# 값이 비밀인 이름. token은 코드에 흔해서(token = get_token()) 환경 변수처럼 대문자로 쓴 것만 본다
_SECRET_NAME = (r"(?:password|passwd|secret|private[_\-]?key|api[_\-]?key|"
                r"(?:access|auth|refresh)[_\-]?token)")
# password=..., secret: ... 형태의 할당: 이름은 남기고 값만 가린다.
# 이름 앞부분은 패턴에 넣지 않는다. `[\w.\-]*`로 시작하면 "a.a.a…" 입력에서 시간이 제곱으로 늘어 Hook timeout을 넘긴다
ASSIGNMENT = re.compile(
    r"((?i:" + _SECRET_NAME + r"|pwd)[\w.\-]{0,40}|TOKEN[A-Z0-9_]{0,40})"
    r"(\\?[\"']?\s*[=:](?!=)\s*)"
    r"(?![\[({]|[\w.]+\()"  # SECRET_PATTERNS = [ ..., _TOKEN = re.compile(...) 같은 코드는 값이 아니다
    r"(\\?\"[^\"\n]+\"|\\?'[^'\n]+'|[^\s,;&\"'`}\])]+)"
)
SENSITIVE_KEY = re.compile(r"(?i)" + _SECRET_NAME)  # dict 키가 이 이름이면 값은 할당 형태가 아니어도 가린다
# 고엔트로피 후보: 구분자(_ - / .) 없는 32자 이상 덩어리. 경로·식별자·hex 해시는 걸리지 않게 한다.
# _와 -를 넣으면 fixture 파일 이름(PostToolUse_Bash_20261104T155827_976661) 같은 것이 걸린다 (실제 DB에서 확인)
HIGH_ENTROPY = re.compile(r"(?<![A-Za-z0-9+=])[A-Za-z0-9+=]{32,}(?![A-Za-z0-9+=])")
ENTROPY_MIN = 4.3

# 명령에서 경로로 볼 토큰, Grep 결과 줄 맨 앞의 파일 경로
_PATH_TOKEN = re.compile(r"[^\s'\"`;|&<>()=]+")
_GREP_PATH = re.compile(r"(?:[A-Za-z]:)?[^:\n]+(?=:)")

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


# ---------- 경로 ----------

def vibelog_home():
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise RuntimeError("LOCALAPPDATA가 없음")
    return os.path.join(base, "VibeLog")


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


# ---------- ULID (python-ulid를 쓸 수 없어 직접 만든다) ----------

def new_ulid():
    value = (time.time_ns() // 1_000_000) << 80 | secrets.randbits(80)
    out = []
    for _ in range(26):
        out.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(out))


# ---------- 등록 확인 ----------

def find_project(home, cwd):
    """cwd가 속한 등록 프로젝트를 돌려준다. 여러 개면 가장 깊은 루트."""
    try:
        with open(os.path.join(home, "projects.json"), encoding="utf-8") as f:
            registry = json.load(f)
    except FileNotFoundError:
        return None
    target = _norm(cwd)
    best = None
    for project in registry.get("projects", []):
        root = _norm(project["root_path"])
        if target == root or target.startswith(root.rstrip(os.sep) + os.sep):
            if best is None or len(root) > len(_norm(best["root_path"])):
                best = project
    return best


def remember_dropped(home, cwd):
    """미등록 폴더에서 버린 이벤트를 폴더당 파일 하나로 기록한다 (`vibelog doctor`용, PRD 8장)."""
    import hashlib

    key = hashlib.sha1(_norm(cwd).encode("utf-8")).hexdigest()[:16]
    record = {"cwd": cwd, "last_seen": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    atomic_write(os.path.join(home, "spool", "_dropped"), key + ".json", json.dumps(record, ensure_ascii=False))


# ---------- 제외 경로 ----------

def load_ignore(root):
    patterns = []
    try:
        with open(os.path.join(root, ".vibelogignore"), encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    patterns.append(line.replace("\\", "/"))
    except OSError:
        pass
    return patterns


def is_excluded(path, root, extra):
    """PRD 10장 제외 경로. 프로젝트 안이면 루트 기준 상대 경로로, 밖이면 절대 경로로 판단한다."""
    full = os.path.abspath(os.path.join(root, path))
    try:
        rel = os.path.relpath(full, root)
        inside = not rel.startswith("..")
    except ValueError:  # 다른 드라이브
        inside = False
    parts = (rel if inside else full).replace("\\", "/").split("/")
    parts = [p for p in parts if p and p != "."]
    if not parts:
        return False
    rel_posix = "/".join(parts)
    name = parts[-1]
    if any(p.lower() in EXCLUDED_DIRS for p in parts[:-1]) or name.lower() in EXCLUDED_DIRS:
        return True
    if any(fnmatch.fnmatch(name, pat) for pat in EXCLUDED_NAMES):
        return True
    for pat in extra:
        if pat.endswith("/"):
            if any(fnmatch.fnmatch(p, pat.rstrip("/")) for p in parts):
                return True
        elif "/" in pat.strip("/"):
            if fnmatch.fnmatch(rel_posix, pat.strip("/")) or fnmatch.fnmatch(rel_posix, pat.strip("/") + "/*"):
                return True
        elif any(fnmatch.fnmatch(p, pat) for p in parts):
            return True
    return False


def mentions_excluded(command, base, root, extra):
    """명령에 제외 경로(.env, 키 파일 등)로 보이는 인자가 있으면 True. base는 상대 경로의 기준 폴더."""
    for token in _PATH_TOKEN.findall(command):
        if ("://" not in token and any(c in token for c in "./\\")
                and is_excluded(os.path.join(base, token), root, extra)):
            return True
    return False


def _drop_output(payload):
    for key in ("tool_response", "error"):  # 실패 이벤트는 출력이 error에 온다
        if key in payload:
            payload[key] = EXCLUDED


def _drop_grep_lines(payload, cwd, root, extra):
    """Grep 결과에서 제외 경로 파일의 줄을 뺀다 (`.env:3:KEY=값`)."""
    response = payload.get("tool_response")
    content = response.get("content") if isinstance(response, dict) else None
    if not isinstance(content, str):
        return

    def excluded(line):
        path = _GREP_PATH.match(line)
        return path is not None and is_excluded(os.path.join(cwd, path.group(0)), root, extra)

    response["content"] = "\n".join(line for line in content.split("\n") if not excluded(line))


def strip_excluded(payload, root):
    """제외 경로 파일을 다룬 도구 이벤트에서 그 내용을 지운다. 경로와 명령 첫 줄은 남긴다."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return payload
    extra = load_ignore(root)
    cwd = payload.get("cwd") or root

    command = tool_input.get("command")
    if isinstance(command, str):
        if mentions_excluded(command, cwd, root, extra):
            _drop_output(payload)
            first, newline, _ = command.partition("\n")  # 둘째 줄부터는 heredoc 본문일 수 있다
            if newline:
                tool_input["command"] = f"{first} {EXCLUDED}"
        return payload

    paths = [tool_input[k] for k in PATH_KEYS if isinstance(tool_input.get(k), str)]
    targets = paths + ([tool_input["glob"]] if isinstance(tool_input.get("glob"), str) else [])
    if any(is_excluded(os.path.join(cwd, p), root, extra) for p in targets):
        payload["tool_input"] = {k: tool_input[k] for k in PATH_KEYS if k in tool_input}
        payload["tool_input"]["_vibelog"] = "excluded"
        _drop_output(payload)
    elif payload.get("tool_name") == "Grep":
        _drop_grep_lines(payload, cwd, root, extra)
    return payload


# ---------- 비밀정보 마스킹 ----------

def _entropy(s):
    n = len(s)
    counts = {}
    for c in s:
        counts[c] = counts.get(c, 0) + 1
    return -sum(v / n * math.log2(v / n) for v in counts.values())


def _high_entropy(match):
    s = match.group(0)
    if (any(c.isdigit() for c in s) and any(c.islower() for c in s) and any(c.isupper() for c in s)
            and _entropy(s) >= ENTROPY_MIN):
        return REDACTED
    return s


def mask_text(text):
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    text = ASSIGNMENT.sub(lambda m: m.group(1) + m.group(2) + REDACTED, text)
    text = HIGH_ENTROPY.sub(_high_entropy, text)
    if len(text) > MAX_FIELD_CHARS:
        text = text[:MAX_FIELD_CHARS] + f"…[TRUNCATED {len(text) - MAX_FIELD_CHARS} chars]"
    return text


def mask(value, key=None):
    if isinstance(value, dict):
        return {k: mask(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v, key) for v in value]
    if isinstance(value, str):
        return REDACTED if key and SENSITIVE_KEY.search(key) else mask_text(value)
    return value


def mask_payload(payload):
    """Hook 입력 전체를 마스킹한다. 식별 필드는 최상위에서만 그대로 둔다 (tool_input 안의 "source"는 내용이다)."""
    return {k: (v if k in STRUCTURAL_KEYS else mask(v, k)) for k, v in payload.items()}


# ---------- agy(Antigravity CLI) 입력 변환 ----------

AGY_TOOLS = {"edit_file": "Edit", "write_file": "Write", "run_command": "Bash", "read_file": "Read"}
AGY_ARGS = {"Path": "file_path", "Target": "old_string", "Replacement": "new_string",
            "Content": "content", "CommandLine": "command"}
AGY_TAIL_BYTES = 1_000_000  # Stop 때 transcript에서 읽는 끝부분 (긴 대화에서도 Hook 시간을 일정하게)


def from_agy(payload):
    """agy Hook 입력(camelCase)을 Claude 형식으로 바꾼다. 버릴 이벤트면 None.

    - PreInvocation은 모델 호출마다 온다. 사용자 메시지 뒤 첫 호출(invocationNum 0)만 UserPromptSubmit으로 쓴다.
    - 턴 id가 없어 UserPromptSubmit에 prompt_id("step-<initialNumSteps>")를 붙인다. initialNumSteps는 그 턴 USER_INPUT
      단계 번호 + 1이므로, Stop은 transcript의 마지막 USER_INPUT으로 같은 prompt_id를 만든다 (Stop 입력에는 턴을 구별할
      값이 없어, 이것이 없으면 내용이 같은 두 턴의 Stop이 중복 제거된다). 도구 실행은 ingest가 마지막 턴에 붙인다.
    - 실패해도 `error`가 비는 run_command는 PostToolUse로 두고, 종료 코드는 ingest가 tool_response에서 읽는다.
    """
    event = payload.get("hookEventName")
    out = {k: v for k, v in payload.items()
           if k not in ("conversationId", "hookEventName", "transcriptPath", "lastUserInput", "toolCall", "result")}
    out["session_id"] = payload.get("conversationId")
    out["transcript_path"] = payload.get("transcriptPath")
    if event == "PreInvocation":
        if payload.get("invocationNum") != 0:
            return None
        event = "UserPromptSubmit"
        out["prompt"] = payload.get("lastUserInput")
        out["prompt_id"] = f"step-{payload.get('initialNumSteps')}"
    elif event == "PostToolUse":
        call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        name = call.get("name")
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        out["tool_name"] = AGY_TOOLS.get(name, name)
        out["tool_input"] = {AGY_ARGS.get(k, k): v for k, v in args.items()}
        out["tool_use_id"] = call.get("id")
        result = payload.get("result")
        if name == "write_file":  # Claude Write처럼 새 파일인지 남긴다 (ingest._edit_files)
            created = isinstance(result, str) and "Created file." in result
            out["tool_response"] = {"type": "create" if created else "update", "content": result}
        else:
            out["tool_response"] = result
        if payload.get("error"):
            event = "PostToolUseFailure"
    elif event == "Stop":
        user_step, answer = agy_last_turn(payload.get("transcriptPath"))
        if user_step is not None:
            out["prompt_id"] = f"step-{user_step + 1}"
        if answer:
            out["last_assistant_message"] = answer
    out["hook_event_name"] = event
    return out


def agy_last_turn(path):
    """transcript 끝부분에서 (마지막 USER_INPUT의 step_index, 그 뒤의 마지막 모델 응답 content). 못 읽으면 None."""
    if not isinstance(path, str) or not path:
        return None, None
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - AGY_TAIL_BYTES))
            data = f.read()
    except OSError:
        return None, None
    user_step = answer = None
    for line in data.split(b"\n"):
        try:
            step = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue  # 잘린 첫 줄, 쓰이는 중인 마지막 줄
        if not isinstance(step, dict):
            continue
        if step.get("type") == "USER_INPUT":
            index = step.get("step_index")
            user_step = index if isinstance(index, int) and not isinstance(index, bool) else None
            answer = None
        elif step.get("type") == "PLANNER_RESPONSE" and isinstance(step.get("content"), str) and step["content"]:
            answer = step["content"]
    return user_step, answer


# ---------- 스풀 ----------

def atomic_write(directory, name, text):
    os.makedirs(directory, exist_ok=True)
    final = os.path.join(directory, name)
    tmp = final + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, final)


def provider_from(argv):
    if "--provider" in argv:
        i = argv.index("--provider")
        value = argv[i + 1] if i + 1 < len(argv) else ""
        if value not in PROVIDERS:
            raise ValueError(f"알 수 없는 provider: {value!r}")
        return value
    return "claude"


def main(argv, raw):
    provider = provider_from(argv)
    home = vibelog_home()
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Hook 입력이 객체가 아님: {type(payload).__name__}")
    if provider == "agy":
        payload = from_agy(payload)
        if payload is None:
            return
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        raise ValueError("Hook 입력에 cwd가 없음")

    project = find_project(home, cwd)
    if project is None:
        remember_dropped(home, cwd)
        return
    if not project.get("capture_enabled", True):
        return

    payload = mask_payload(strip_excluded(payload, project["root_path"]))
    ulid = new_ulid()
    record = {
        "v": 1,
        "id": ulid,
        "provider": provider,
        "project_id": project.get("id"),
        "received_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "payload": payload,
    }
    if payload.get("hook_event_name") in SNAPSHOT_EVENTS:
        record["snapshot"] = take_snapshot(home, project, ulid)
    atomic_write(os.path.join(home, "spool", provider), ulid + ".json", json.dumps(record, ensure_ascii=False))


def take_snapshot(home, project, name):
    """Git 스냅샷을 뜬다. 실패해도 이벤트는 버리지 않고 snapshot에 이유만 남긴다."""
    if not project.get("snapshot_enabled", True):
        return {"skipped": "disabled"}
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        if here not in sys.path:
            sys.path.insert(0, here)
        import snapshot

        return snapshot.take(project["root_path"], os.path.join(home, "tmp"), project.get("id") or "_", name)
    except Exception as exc:
        log_error()
        return {"skipped": "error", "error": str(exc)[:500]}


def log_error():
    try:
        import traceback

        spool = os.path.join(vibelog_home(), "spool")
        os.makedirs(spool, exist_ok=True)
        with open(os.path.join(spool, "_errors.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%dT%H:%M:%S") + " hook.py\n" + traceback.format_exc() + "\n")
    except BaseException:
        pass


def run():
    try:
        if os.environ.get("VIBELOG_DISABLE") == "1":
            return
        main(sys.argv[1:], sys.stdin.buffer.read())
    except BaseException:
        log_error()


if __name__ == "__main__":
    run()
    os._exit(0)
