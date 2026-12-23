"""노트 생성: 자료 모으기 → claude -p → 검사 → DB·로컬 Markdown (PRD 7장).

`vibelog note` 흐름:
1. 스풀을 먼저 비운다 (ingest.run_once).
2. 대기(pending) 노트를 다시 시도한다 (지난번 claude -p 실패·한도).
3. 범위를 정한다: 기본(오늘 끝난 세션 중 노트 없는 것), --session, --commit, --since.
   기본 모드는 변경 파일 0개이고 턴 3개 미만인 세션(질문만 한 세션)을 건너뛴다.
4. 범위마다 notes 행을 먼저 만들고(pending) → tmp/note-<id>/context.md·prompt.md → claude -p (실패하면 1회 재시도)
   → Pydantic 검사 → 근거 검사 → notes(draft)·note_evidence·notes/<id>.md.

근거 규칙 (CLAUDE.md "노트 생성"):
- 자료 항목마다 근거 ID를 붙인다. E<n> = events 행, F<n> = file_changes 행.
- evidence_refs가 없거나 자료에 없는 ID를 하나라도 가리키는 주장은 inferred(= "추론")로 표시하고, 없는 ID는 지운다.
- verification은 모델의 답이 아니라 테스트 로그로 정한다: 로그가 없으면 "미실행", 있으면 마지막 테스트 실행 결과.
- 트러블슈팅(P1): 실패한 명령을 가리키지 않는 항목은 버린다. 마지막 실패 뒤에 성공한 명령이 fixed_refs에 있을 때만 "해결".
  항목에는 실패 명령과 오류 출력 앞부분을 자료에서 붙이고, troubleshooting 테이블에 항목별로 저장한다.

외부 전송은 claude -p 한 곳뿐이고, `VIBELOG_DISABLE=1` 환경에서 읽기 전용 도구(Read, Grep, Glob)만 켜서 프로젝트 루트에서 실행한다.
보내기 전에 제외 경로를 빼고 비밀정보를 한 번 더 마스킹한다 (PRD 10장).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from pydantic import ValidationError

from vibelog import db
from vibelog import hook as redact  # 제외 경로·마스킹 규칙은 Hook과 같은 것을 쓴다
from vibelog.schema import CRITERIA, MAX_CRITERION, Claim, CommandLog, Issue, Note, RubricItem, prompt_schema

PROMPT_TEMPLATE = Path(__file__).resolve().parents[2] / "prompts" / "note.md"
READONLY_TOOLS = "Read,Grep,Glob"
AI_TITLE = "AI 노트 · VibeLog 자동 생성"
CLAUDE_TIMEOUT_S = 900

MIN_TURNS = 3              # 기본 모드: 변경 파일 0개이고 턴이 이보다 적으면 건너뜀
DIFF_BUDGET = 60_000       # 바이트. 넘으면 파일별 stat + 핵심 파일 TOP_FILES개만 전문
TOP_FILES = 3               # v1.10: 5 → 3 (사용량 보호)
MAX_PATCH = 20_000         # 전문을 넣는 파일 하나의 최대 글자 수
MAX_OUTPUT = 1_500         # 실패한 명령·도구의 출력 (성공한 일반 명령의 출력은 넣지 않는다)
MAX_COMMAND = 200          # 자료에 넣는 명령: 첫 줄만 이 길이까지 (의도만 알면 된다, 2026-12-02 사용자 결정)
NOTE_MODEL = "sonnet"      # 노트는 모두 Sonnet이 쓴다 (사용량 보호, 2026-12-02 사용자 결정)
MAX_TEST_OUTPUT = 4_000    # 테스트 명령 출력 (끝부분 요약이 중요)
MAX_ANSWER = 1_000         # AI 답변 (v1.10: 3,000 → 1,000. 질문과 작업을 이해할 만큼만)
MAX_QUESTION = 4_000
MAX_BEFORE = 400           # 질문 바로 앞 Claude 메시지의 끝부분
MAX_ERROR = 1_500          # 트러블슈팅 항목에 붙이는 오류 출력
MAX_INPUT_BYTES = 300_000  # claude -p에 보내는 지시문+자료 상한. 넘으면 --allow-large 없이는 보내지 않는다 (사용량 보호)
EXCLUDED_OUTPUT = "(출력 생략: 제외 경로를 다룬 명령)"
# 터미널 색상·제어 코드 (CSI, OSC). 테스트 도구 출력에 섞여 오고, 그대로 두면 노트·Notion에 `[2m` 같은 잔해가 보인다
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
# 검색용: 복사하면 ESC가 빠지고 `[2m`, 끝이 잘린 `[2` 같은 잔해가 남는다. 검색어와 저장된 글 양쪽에서 지운다
_ANSI_LEFTOVER = re.compile(r"\[(?:[0-9;]+m?|m)")

COMMAND_TOOLS = ("Bash", "PowerShell")
TOOL_LABELS = {"claude": "Claude", "codex": "Codex", "agy": "Antigravity"}  # 노트 머리말·Notion Tool 속성
TEST_COMMAND = re.compile(
    r"(?i)\b(?:pytest|py\.test|unittest|tox|nox|vitest|jest|(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test"
    r"|go\s+test|cargo\s+test|dotnet\s+test|mvnw?\b[^\n]*\btest|gradlew?\b[^\n]*\btest)\b")
# 종료 코드 0이어도(파이프로 tail 등) 출력에 실패 요약이 있으면 실패로 본다
TEST_FAILED = re.compile(r"(?i)\b[1-9]\d*\s+(?:failed|errors?)\b")

ATTRIBUTION = {"observed": "AI가 수정", "correlated": "이 작업 중 변경", "uncertain": "관련 추정", "user": "사용자 수정"}


class ScopeError(ValueError):
    """범위를 정할 수 없음 (세션·커밋을 못 찾음 등). 사용자에게 그대로 보여준다."""


class ClaudeError(RuntimeError):
    """claude -p를 쓸 수 없음 (실행 실패, 오류 응답, 사용량 한도)."""


class NoteFailed(RuntimeError):
    pass


class NoteTooLarge(RuntimeError):
    """자료가 MAX_INPUT_BYTES를 넘어 claude -p를 부르지 않았다. 사용자에게 그대로 보여준다."""


# ---------- 범위 ----------

@dataclass
class Plan:
    project_id: str
    scope: dict


@dataclass
class Report:
    created: list[tuple[str, Path]] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _local_date(ts: str) -> date:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().date()


def _epoch(ts: str) -> float:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def _in(ids: list[str]) -> str:
    return ",".join("?" * len(ids))


def _session_turns(conn, session_id: str) -> list[str]:
    return [r["id"] for r in conn.execute("SELECT id FROM turns WHERE session_id = ? ORDER BY ordinal", (session_id,))]


def _ai_change_count(conn, turn_ids: list[str]) -> int:
    if not turn_ids:
        return 0
    return conn.execute(f"SELECT COUNT(*) FROM file_changes WHERE attribution != 'user' AND turn_id IN ({_in(turn_ids)})",
                        turn_ids).fetchone()[0]


def note_title(row) -> str:
    """노트 제목: Notion에서 고친 제목(notes.title)이 있으면 그것, 없으면 AI 제목."""
    return row["title"] or json.loads(row["body_json"])["note"]["title"]


def _note_for(conn, kind: str, key: str, value: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM notes WHERE json_extract(scope_json, '$.kind') = ? AND json_extract(scope_json, ?) = ?"
        " ORDER BY created_at LIMIT 1", (kind, f"$.{key}", value)).fetchone()


def plan_default(conn, today: date | None = None) -> tuple[list[Plan], list[str]]:
    """오늘 끝난 세션 중 노트가 없는 것. (계획, 건너뛴 세션 설명)"""
    today = today or date.today()
    plans, skipped = [], []
    for s in conn.execute("SELECT * FROM sessions WHERE status = 'ended' AND ended_at IS NOT NULL ORDER BY started_at"):
        if _local_date(s["ended_at"]) != today or _note_for(conn, "session", "session_id", s["id"]):
            continue
        turns = _session_turns(conn, s["id"])
        changes = _ai_change_count(conn, turns)
        if changes == 0 and len(turns) < MIN_TURNS:
            skipped.append(f"세션 {s['external_session_id'][:8]} (턴 {len(turns)}개, 변경 파일 0개)")
            continue
        plans.append(Plan(s["project_id"], {"kind": "session", "session_id": s["id"], "turn_ids": turns}))
    return plans, skipped


def find_session(conn, ident: str) -> sqlite3.Row:
    """세션 id 또는 외부 세션 id의 앞부분으로 세션 하나를 찾는다."""
    prefix = ident.replace("%", "").replace("_", "")
    rows = conn.execute("SELECT * FROM sessions WHERE id = ? OR external_session_id LIKE ? ORDER BY started_at",
                        (ident, prefix + "%")).fetchall() if prefix else []
    if not rows:
        raise ScopeError(f"세션을 찾을 수 없습니다: {ident}")
    if len(rows) > 1:
        raise ScopeError(f"'{ident}'로 시작하는 세션이 여러 개입니다: "
                         + ", ".join(r["external_session_id"][:12] for r in rows))
    return rows[0]


def plan_session(conn, ident: str) -> Plan:
    s = find_session(conn, ident)
    turns = _session_turns(conn, s["id"])
    if not turns:
        raise ScopeError(f"세션 {s['external_session_id'][:8]}에 턴이 없습니다.")
    return Plan(s["project_id"], {"kind": "session", "session_id": s["id"], "turn_ids": turns})


def _git_out(root: str, *args: str) -> str:
    out = subprocess.run(["git", "-C", root, *args], shell=False, capture_output=True, timeout=30)
    if out.returncode != 0:
        raise ScopeError(f"git {args[0]} 실패: {out.stderr.decode('utf-8', 'replace').strip()}")
    return out.stdout.decode("utf-8", "replace").strip()


def project_at(conn, cwd: Path) -> sqlite3.Row:
    """cwd가 속한 등록 프로젝트 (여러 개면 가장 깊은 루트)."""
    target = os.path.normcase(str(cwd.resolve()))
    best = None
    for p in conn.execute("SELECT * FROM projects"):
        root = os.path.normcase(str(Path(p["root_path"]).resolve()))
        if target == root or target.startswith(root.rstrip(os.sep) + os.sep):
            if best is None or len(root) > len(os.path.normcase(best["root_path"])):
                best = p
    if best is None:
        raise ScopeError(f"현재 폴더가 등록된 프로젝트가 아닙니다: {cwd} (프로젝트 폴더에서 실행하세요)")
    return best


def plan_commit(conn, sha: str, cwd: Path) -> Plan:
    """그 커밋에 들어간 파일을 바꾼 턴들 (커밋 시각 전에 시작한 턴만)."""
    project = project_at(conn, cwd)
    root = project["root_path"]
    try:
        full = _git_out(root, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    except ScopeError:
        raise ScopeError(f"{project['name']}에서 커밋을 찾을 수 없습니다: {sha}") from None
    files = [f for f in _git_out(root, "show", "--name-only", "--no-renames", "--format=", full).splitlines() if f]
    committed = float(_git_out(root, "show", "-s", "--format=%ct", full))
    if not files:
        raise ScopeError(f"커밋 {full[:10]}에 바뀐 파일이 없습니다.")
    rows = conn.execute(
        f"SELECT t.id, MIN(e.received_at) AS started FROM turns t JOIN sessions s ON s.id = t.session_id"
        f" JOIN file_changes fc ON fc.turn_id = t.id LEFT JOIN events e ON e.turn_id = t.id"
        f" WHERE s.project_id = ? AND fc.attribution != 'user' AND fc.path IN ({_in(files)})"
        f" GROUP BY t.id ORDER BY s.started_at, t.ordinal", (project["id"], *files)).fetchall()
    turns = [r["id"] for r in rows if r["started"] and _epoch(r["started"]) <= committed + 1]
    if not turns:
        raise ScopeError(f"커밋 {full[:10]}의 파일을 바꾼 턴이 없습니다.")
    return Plan(project["id"], {"kind": "commit", "sha": full, "turn_ids": turns})


def plan_since(conn, spec: str, now: datetime | None = None) -> list[Plan]:
    m = re.fullmatch(r"\s*(\d+)\s*([mhd])\s*", spec)
    if not m:
        raise ScopeError(f"--since 형식이 아닙니다: {spec} (예: 30m, 2h, 1d)")
    unit = {"m": "minutes", "h": "hours", "d": "days"}[m.group(2)]
    delta = timedelta(**{unit: int(m.group(1))})
    cutoff = ((now or datetime.now(timezone.utc)) - delta).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        "SELECT t.id, s.project_id FROM turns t JOIN sessions s ON s.id = t.session_id"
        " WHERE EXISTS (SELECT 1 FROM events e WHERE e.turn_id = t.id AND e.received_at >= ?)"
        " ORDER BY s.started_at, t.ordinal", (cutoff,)).fetchall()
    by_project: dict[str, list[str]] = {}
    for r in rows:
        by_project.setdefault(r["project_id"], []).append(r["id"])
    if not by_project:
        raise ScopeError(f"최근 {spec} 안에 턴이 없습니다.")
    return [Plan(pid, {"kind": "since", "since": spec, "from": cutoff, "turn_ids": turns})
            for pid, turns in by_project.items()]


def _existing_note(conn, plan: Plan) -> sqlite3.Row | None:
    kind = plan.scope["kind"]
    key = {"session": "session_id", "commit": "sha"}.get(kind)
    return _note_for(conn, kind, key, plan.scope[key]) if key else None


def _open_note(conn, plan: Plan) -> str:
    """범위에 해당하는 notes 행 id. 같은 세션·커밋의 노트가 있으면 그것을 다시 만든다."""
    existing = _existing_note(conn, plan)
    scope_json = json.dumps(plan.scope, ensure_ascii=False)
    if existing:
        conn.execute("UPDATE notes SET scope_json = ?, updated_at = ? WHERE id = ?", (scope_json, db.now(), existing["id"]))
        return existing["id"]
    note_id = db.new_id()
    conn.execute("INSERT INTO notes (id, project_id, scope_json, status, created_at, updated_at)"
                 " VALUES (?, ?, ?, 'pending', ?, ?)", (note_id, plan.project_id, scope_json, db.now(), db.now()))
    return note_id


def _searchable(text: str) -> str:
    """검색 비교용: 색상 코드와 그 잔해를 지우고, 공백을 하나로, 대소문자를 무시한다."""
    return " ".join(_ANSI_LEFTOVER.sub("", ANSI.sub("", text)).split()).casefold()


def search_troubleshooting(conn, terms: list[str], project: str | None = None, limit: int = 10) -> list[dict]:
    """`vibelog search`용 (PRD 9장 "트러블슈팅 검색"). 로컬 DB만 읽는다.

    검색어가 모두 들어간 항목만(AND, 대소문자 무시) 최신순으로. 대상은 제목·증상·원인·해결·상태·실패 명령과 오류 출력.
    """
    needles = [n for n in (_searchable(t) for t in terms) if n]
    if not needles:
        return []
    rows = conn.execute(
        "SELECT t.*, p.name AS project, n.body_json AS note_body, n.title AS note_title FROM troubleshooting t"
        " JOIN projects p ON p.id = t.project_id JOIN notes n ON n.id = t.note_id"
        " WHERE t.removed = 0 AND (? IS NULL OR p.name = ?) ORDER BY t.created_at DESC, t.position DESC",
        (project, project)).fetchall()
    found = []
    for r in rows:
        item = json.loads(r["body_json"])["issue"]
        logs = [*item.get("failures", []), *item.get("fixed", [])]
        haystack = _searchable("\n".join([item["title"], item["symptom"], item["cause"], item["resolution"],
                                          item["status"], *(f"{log['command']}\n{log['output']}" for log in logs)]))
        if not all(n in haystack for n in needles):
            continue
        note = (r["note_title"] or json.loads(r["note_body"])["note"]["title"]) if r["note_body"] else ""
        found.append({"date": _local_date(r["created_at"]).strftime("%m-%d"), "project": r["project"],
                      "status": r["status"], "title": item["title"], "cause": item["cause"],
                      "resolution": item["resolution"], "note": note, "notion_page_id": r["notion_page_id"]})
        if len(found) >= limit:
            break
    return found


WEEK_GOAL = 3    # PRD 2장 North Star: 주 3개 승인
WEEKS_SHOWN = 4


def week_review(conn, last: bool = False, today: date | None = None) -> dict:
    """`vibelog week`용 (PRD 2장 "주간 회고"). 로컬 DB만 읽는다. 한 주는 로컬 시각 월~일.

    승인 수는 노트를 만든 날짜의 주로 센다 (승인한 시각은 DB에 없다). 보관한 노트(notes.archived)는 Draft와
    미해결 항목에서 빼고, 승인 수에는 넣는다.
    """
    today = today or date.today()
    week = timedelta(weeks=1)
    this_monday = today - timedelta(days=today.weekday())
    monday = this_monday - week if last else this_monday

    def week_of(ts: str) -> date:
        day = _local_date(ts)
        return day - timedelta(days=day.weekday())

    notes = conn.execute("SELECT n.*, p.name AS project FROM notes n JOIN projects p ON p.id = n.project_id"
                         " ORDER BY n.created_at, n.id").fetchall()
    approved: dict[date, int] = {}
    for n in notes:
        if n["status"] == "published":
            approved[week_of(n["created_at"])] = approved.get(week_of(n["created_at"]), 0) + 1

    # 진행 중인 이번 주가 아직 목표에 못 미치면 지난 주부터 센다
    cursor = monday - week if monday == this_monday and approved.get(monday, 0) < WEEK_GOAL else monday
    streak = 0
    while approved.get(cursor, 0) >= WEEK_GOAL:
        streak += 1
        cursor -= week

    drafts = [{"date": _local_date(n["created_at"]).strftime("%m-%d"), "project": n["project"],
               "title": note_title(n), "notion_page_id": n["notion_page_id"]}
              for n in notes if n["status"] == "draft" and not n["archived"]]

    sessions = []
    for s in conn.execute("SELECT s.*, p.name AS project FROM sessions s JOIN projects p ON p.id = s.project_id"
                          " ORDER BY s.started_at, s.id").fetchall():
        if week_of(s["started_at"]) != monday:
            continue
        note = _note_for(conn, "session", "session_id", s["id"])
        if note and note["status"] != "pending":  # 생성에 실패해 대기 중인 노트는 아직 읽을 수 없다
            continue
        turns = _session_turns(conn, s["id"])
        if _ai_change_count(conn, turns) == 0 and len(turns) < MIN_TURNS:
            continue
        first = conn.execute("SELECT prompt_text FROM turns WHERE session_id = ? ORDER BY ordinal LIMIT 1",
                             (s["id"],)).fetchone()
        started = datetime.fromisoformat(s["started_at"].replace("Z", "+00:00")).astimezone()
        sessions.append({"id": s["external_session_id"][:8], "project": s["project"], "status": s["status"],
                         "tool": tool_label(s["provider"]),
                         "started": started.strftime("%m-%d %H:%M"),
                         "question": " ".join((first["prompt_text"] or "").split())[:200]})

    issues = [{"date": _local_date(r["created_at"]).strftime("%m-%d"), "project": r["project"],
               "title": json.loads(r["body_json"])["issue"]["title"], "notion_page_id": r["notion_page_id"]}
              for r in conn.execute(
                  "SELECT t.*, p.name AS project FROM troubleshooting t JOIN projects p ON p.id = t.project_id"
                  " JOIN notes n ON n.id = t.note_id"
                  " WHERE t.removed = 0 AND t.status = '미해결' AND n.archived = 0 ORDER BY t.created_at, t.position")]

    return {"monday": monday, "sunday": monday + timedelta(days=6), "current": monday == this_monday,
            "approved": approved.get(monday, 0), "goal": WEEK_GOAL, "streak": streak,
            "recent": [(m, approved.get(m, 0)) for m in (monday - week * i for i in range(WEEKS_SHOWN - 1, -1, -1))],
            "drafts": drafts, "sessions": sessions, "issues": issues}


def list_sessions(conn, limit: int) -> list[dict]:
    """마지막 활동이 최근인 세션부터, 턴이 있는 것만 (턴이 없으면 노트를 만들 수 없다). `vibelog sessions`용.

    이어서 작업한(resume) 세션은 세션 id가 그대로라 시작 시각으로는 오늘 작업이 묻힌다. 그래서 마지막 이벤트로 정렬한다.
    이벤트 id는 Hook이 이벤트를 받은 시각의 ULID라, 가장 큰 id가 마지막 활동이다 (received_at은 워커가 읽은 시각).
    """
    from ulid import ULID

    rows = conn.execute(
        "SELECT s.*, p.name AS project, (SELECT COUNT(*) FROM turns t WHERE t.session_id = s.id) AS turns,"
        " (SELECT prompt_text FROM turns t WHERE t.session_id = s.id ORDER BY ordinal LIMIT 1) AS first_prompt,"
        " (SELECT MAX(e.id) FROM events e WHERE e.session_id = s.id) AS last_event"
        " FROM sessions s JOIN projects p ON p.id = s.project_id WHERE turns > 0"
        " ORDER BY last_event DESC, s.id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        note = _note_for(conn, "session", "session_id", r["id"])
        last = ULID.from_str(r["last_event"]).datetime.astimezone()
        turns = _session_turns(conn, r["id"])
        new_turns = []  # 노트 뒤에 늘어난 턴 (v1.12). 생성에 실패해 대기 중인 노트는 아직 내용이 없으니 세지 않는다
        if note and note["body_json"]:
            noted = set(json.loads(note["scope_json"])["turn_ids"])
            new_turns = [t for t in turns if t not in noted]
        out.append({
            "id": r["external_session_id"][:8], "project": r["project"], "status": r["status"],
            "tool": tool_label(r["provider"]),
            "started": last.strftime("%m-%d %H:%M"), "turns": r["turns"],
            "changes": _ai_change_count(conn, turns),
            "note": ("archived" if note["archived"] else note["status"]) if note else "-",
            "new_turns": len(new_turns), "new_changes": _ai_change_count(conn, new_turns),
            "title": note_title(note) if note and note["body_json"] else None,
            "question": " ".join((r["first_prompt"] or "").split())[:200],  # 화면 길이는 cli가 자른다
        })
    return out


# ---------- 자료 모으기 ----------

@dataclass
class Ref:
    type: str                 # event | file_change
    id: str
    desc: str
    test: bool | None = None  # 테스트 명령이면 통과 여부
    outcome: str = ""         # 명령이면 성공 | 실패 | 결과 모름 (트러블슈팅 검사용)
    command: str = ""         # 명령 원문과 출력 (트러블슈팅 항목에 붙인다. 제외 경로를 다룬 명령이면 출력 없음)
    output: str = ""


@dataclass
class Material:
    context: str
    refs: dict[str, Ref]
    # (근거 ID, 턴 번호, 질문, 직전 Claude 메시지 (근거 ID, 끝부분) | None)
    questions: list[tuple[str, int, str, tuple[str, str] | None]]
    tests: list[str]                        # 테스트 실행 근거 ID (시간순)
    scope_text: str
    limited: bool                           # 스냅샷 없는 턴이 있음 → 코드 근거 제한
    tool: str = "Claude"                    # 노트 머리말·Notion Tool 속성. 범위의 세션이 모두 한 도구일 때만 그 도구 (TOOL_LABELS)


def _clip(text: str | None, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    head = limit // 3
    return f"{text[:head]}\n…[{len(text) - limit}자 생략]…\n{text[-(limit - head):]}"


def _fence(text: str, lang: str = "") -> str:
    longest = max((len(m) for m in re.findall(r"`{3,}", text)), default=2)
    mark = "`" * max(3, longest + 1)
    return f"{mark}{lang}\n{text.rstrip()}\n{mark}"


def _quote(text: str) -> str:
    return "\n".join("> " + line for line in (text.strip() or "(비어 있음)").splitlines())


def _tail(text: str, limit: int = MAX_BEFORE) -> str:
    """Claude 메시지의 끝 문단들. 사용자의 다음 질문은 보통 마지막 제안·질문에 대한 답이다."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    picked: list[str] = []
    while paragraphs and (not picked or len(" ".join(picked)) < 120):
        picked.insert(0, paragraphs.pop())
    tail = "\n\n".join(picked)
    if len(tail) > limit:
        return "…" + tail[-limit:]
    return ("…" + tail) if paragraphs else tail


def _stat(patch: str | None) -> tuple[int, int]:
    added = removed = 0
    for line in (patch or "").splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


def scope_text(conn, scope: dict) -> str:
    if scope["kind"] == "session":
        row = conn.execute("SELECT external_session_id FROM sessions WHERE id = ?", (scope["session_id"],)).fetchone()
        return f"세션 {row['external_session_id'][:8]}" if row else "세션"
    if scope["kind"] == "commit":
        return f"커밋 {scope['sha'][:10]}"
    return f"최근 {scope['since']}"


def gather(conn, project: sqlite3.Row, scope: dict) -> Material:
    root = project["root_path"]
    extra = redact.load_ignore(root)
    turn_ids = scope["turn_ids"]
    turns = conn.execute(
        f"SELECT t.*, s.external_session_id, s.provider FROM turns t JOIN sessions s ON s.id = t.session_id"
        f" WHERE t.id IN ({_in(turn_ids)}) ORDER BY s.started_at, t.ordinal", turn_ids).fetchall() if turn_ids else []

    refs: dict[str, Ref] = {}
    counts = {"E": 0, "F": 0}

    def add(prefix: str, ref: Ref) -> str:
        counts[prefix] += 1
        label = f"{prefix}{counts[prefix]}"
        refs[label] = ref
        return label

    questions, tests = [], []
    limited = any(not (t["tree_before"] and t["tree_after"]) for t in turns)
    providers = {t["provider"] for t in turns}
    tool = tool_label(providers.pop()) if len(providers) == 1 else "Claude"  # 여러 도구가 섞이면 Claude
    text = scope_text(conn, scope)
    out = ["# 작업 자료", "", f"- 프로젝트: {project['name']}", f"- 범위: {text}", f"- 턴: {len(turns)}개"]
    if any(t["provider"] == "codex" for t in turns):
        out.append("- 도구: Codex CLI 턴이 있다. Codex가 apply_patch로 고친 파일은 패치로 확인했고(\"AI가 수정\"), "
                   "셸 명령으로 바뀐 파일은 Git diff로만 확인했다(\"이 작업 중 변경\").")
    if any(t["provider"] == "agy" for t in turns):
        out.append("- 도구: Antigravity CLI 턴이 있다. edit_file·write_file로 고친 파일은 도구 입력으로 확인했고(\"AI가 수정\"), "
                   "명령으로 바뀐 파일은 Git diff로만 확인했다(\"이 작업 중 변경\").")
    if limited:
        out.append("- 코드 근거 제한: Git 스냅샷이 없는 턴이 있어, 그 턴의 파일 변경은 도구 입력(Claude Edit/Write, "
                   "Codex apply_patch, agy edit_file/write_file)으로만 확인했다. 셸 명령으로 바뀐 파일은 빠져 있을 수 있다.")

    answer_label: dict[str, str] = {}  # 턴 id → 자료에 넣은 AI 답변의 근거 ID
    for turn in turns:
        session = turn["external_session_id"][:8]
        turn_tool = tool_label(turn["provider"])
        out += ["", f"## 턴 {turn['ordinal']} (세션 {session}, {turn_tool})"]
        events = conn.execute("SELECT * FROM events WHERE turn_id = ? ORDER BY id", (turn["id"],)).fetchall()
        prompt_event = next((e for e in events if e["event_name"] == "UserPromptSubmit"), None)
        stop_event = next((e for e in reversed(events) if e["event_name"] == "Stop"), None)

        if turn["prompt_text"]:
            before = _preceding_message(conn, turn, session, answer_label, add, out, turn_tool)
            label = add("E", Ref("event", prompt_event["id"], f"질문 (턴 {turn['ordinal']}, 세션 {session})")) \
                if prompt_event else "-"
            question = _clip(redact.mask_text(turn["prompt_text"]), MAX_QUESTION)
            questions.append((label, turn["ordinal"], question, before))
            out += ["", f"[{label}] 질문 (턴 {turn['ordinal']})", _quote(question)]

        for e in events:
            if e["event_name"] not in ("PostToolUse", "PostToolUseFailure") or not e["payload_json"]:
                continue
            payload = json.loads(e["payload_json"])
            tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
            failed = e["event_name"] == "PostToolUseFailure"
            if e["tool_name"] in COMMAND_TOOLS:
                command = str(tool_input.get("command") or "")
                response = payload.get("tool_response")
                if failed:
                    output = str(payload.get("error") or "")
                elif isinstance(response, dict):
                    output = "\n".join(str(response.get(k) or "") for k in ("stdout", "stderr")).strip()
                else:
                    output = str(response or "")
                output = ANSI.sub("", output)
                if e["exit_code"] is not None and e["exit_code"] != 0:
                    failed = True
                # Codex(transcript)·agy(result 문구)는 종료 코드를 따로 읽는다. 못 읽었으면 결과를 모른다
                unknown = turn["provider"] != "claude" and e["exit_code"] is None and not failed
                # Hook이 출력을 지웠거나 결과를 모르는 명령은 실패가 아니면 테스트 로그로 세지 않는다 (검증을 지어내지 않음)
                is_test = bool(TEST_COMMAND.search(command)) and (failed or output != redact.EXCLUDED)
                if is_test and TEST_FAILED.search(output):
                    failed, unknown = True, False  # 출력에 실패 요약이 있으면 종료 코드를 몰라도 실패다
                if unknown:
                    is_test = False
                status = "실패" if failed else ("결과 모름" if unknown else "성공")
                excluded = redact.mentions_excluded(command, root, root, extra)
                label = add("E", Ref("event", e["id"], f"명령 · {status}: {_clip(command, 80)}",
                                     test=(not failed) if is_test else None, outcome=status, command=command,
                                     output=EXCLUDED_OUTPUT if excluded else _clip(output, MAX_ERROR)))
                if is_test:
                    tests.append(label)
                out += ["", f"[{label}] 명령 · {'테스트 · ' if is_test else ''}{status}", _fence(_intent(command), "shell")]
                if excluded:
                    out.append(EXCLUDED_OUTPUT)
                elif output and (failed or is_test):  # 성공한 일반 명령의 출력은 노트에 쓸 데가 없다
                    out.append(_fence(_clip(output, MAX_TEST_OUTPUT if is_test else MAX_OUTPUT)))
            elif failed:
                paths = [tool_input.get(k) for k in redact.PATH_KEYS if isinstance(tool_input.get(k), str)]
                if tool_input.get("_vibelog") == "excluded" or any(redact.is_excluded(p, root, extra) for p in paths):
                    continue
                label = add("E", Ref("event", e["id"], f"도구 실패 · {e['tool_name']}"))
                target = f" ({paths[0]})" if paths else ""
                out += ["", f"[{label}] 도구 실패 · {e['tool_name']}{target}",
                        _fence(_clip(str(payload.get("error") or ""), MAX_OUTPUT))]

        if turn["assistant_text"] and stop_event:
            label = add("E", Ref("event", stop_event["id"], f"AI 답변 (턴 {turn['ordinal']}, 세션 {session})"))
            answer_label[turn["id"]] = label
            out += ["", f"[{label}] AI 답변 (턴 {turn['ordinal']})", _quote(_clip(turn["assistant_text"], MAX_ANSWER))]

    out += _changes_section(conn, turns, root, extra, add)
    context = redact.mask_text("\n".join(out) + "\n")
    return Material(context, refs, questions, tests, text, limited, tool)


def tool_label(provider: str) -> str:
    return TOOL_LABELS.get(provider, "Claude")


def _intent(command: str) -> str:
    """자료에 넣는 명령: 의도를 알 만큼만 (첫 줄, MAX_COMMAND자). 트러블슈팅 항목에는 Ref.command의 원문을 쓴다."""
    lines = command.strip().splitlines() or [""]
    first = lines[0] if len(lines) == 1 else f"{lines[0]} …(+{len(lines) - 1}줄)"
    return first if len(first) <= MAX_COMMAND else first[:MAX_COMMAND - 1] + "…"


def _preceding_message(conn, turn, session: str, answer_label: dict[str, str], add, out: list[str],
                       tool: str = "Claude"):
    """같은 세션에서 이 질문 바로 앞의 AI(Claude·Codex·Antigravity) 메시지: (근거 ID, 끝부분) | None.

    앞 턴이 범위 안이면 이미 넣은 AI 답변의 ID를 쓴다. 범위 밖이면(--since, --commit) 끝부분을 자료에 따로 넣는다.
    세션 첫 턴은 None이다 (다른 세션의 메시지는 맥락이 맞는다는 보장이 없어 쓰지 않는다).
    """
    prev = conn.execute(
        "SELECT * FROM turns WHERE session_id = ? AND ordinal < ? AND assistant_text IS NOT NULL AND assistant_text != ''"
        " ORDER BY ordinal DESC LIMIT 1", (turn["session_id"], turn["ordinal"])).fetchone()
    if prev is None:
        return None
    tail = redact.mask_text(_tail(prev["assistant_text"]))
    if prev["id"] in answer_label:
        return answer_label[prev["id"]], tail
    stop = conn.execute("SELECT id FROM events WHERE turn_id = ? AND event_name = 'Stop' ORDER BY id DESC LIMIT 1",
                        (prev["id"],)).fetchone()
    if stop is None:
        return None
    label = add("E", Ref("event", stop["id"], f"직전 {tool} 메시지 (턴 {prev['ordinal']}, 세션 {session}, 범위 밖)"))
    out += ["", f"[{label}] 직전 {tool} 메시지 (턴 {prev['ordinal']}, 이 노트 범위 밖, 끝부분)", _quote(tail)]
    return label, tail


def _changes_section(conn, turns, root: str, extra: list[str], add) -> list[str]:
    turn_ids = [t["id"] for t in turns]
    if not turn_ids:
        return []
    ordinal = {t["id"]: t["ordinal"] for t in turns}
    order = {t["id"]: i for i, t in enumerate(turns)}
    rows = conn.execute(f"SELECT * FROM file_changes WHERE turn_id IN ({_in(turn_ids)})", turn_ids).fetchall()
    rows = sorted((r for r in rows if not redact.is_excluded(r["path"], root, extra)),
                  key=lambda r: (order[r["turn_id"]], r["path"]))
    out = ["", "## 변경 파일"]
    if not rows:
        return out + ["", "(이 범위에서 기록된 파일 변경 없음)"]

    # 파일당 한 줄 (v1.10): 같은 파일을 여러 턴에서 고치면 턴과 +/-를 합친다. 근거 ID는 그 파일의 마지막 변경을 가리킨다
    by_path: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        by_path.setdefault(r["path"], []).append(r)
    items = []
    for path, changes in by_path.items():
        stats = [_stat(r["patch"]) for r in changes]
        added, removed = sum(s[0] for s in stats), sum(s[1] for s in stats)
        where = "프로젝트 밖 파일 · " if Path(path).is_absolute() or re.match(r"^[A-Za-z]:/", path) else ""
        kinds = ", ".join(dict.fromkeys(r["change_type"] for r in changes))
        attribution = where + "/".join(dict.fromkeys(ATTRIBUTION[r["attribution"]] for r in changes))
        turns_text = ", ".join(str(n) for n in dict.fromkeys(ordinal[r["turn_id"]] for r in changes))
        label = add("F", Ref("file_change", changes[-1]["id"], f"{path} · {kinds} · {attribution} (턴 {turns_text})"))
        patch = "\n".join(r["patch"] for r in changes if r["patch"])
        ai = any(r["attribution"] != "user" for r in changes)
        items.append((label, path, kinds, attribution, turns_text, added, removed, patch, ai))

    total = sum(len(i[7].encode("utf-8")) for i in items)
    if total > DIFF_BUDGET:
        ranked = sorted(items, key=lambda i: (i[8], i[5] + i[6]), reverse=True)
        full = {i[0] for i in ranked[:TOP_FILES]}
    else:
        full = {i[0] for i in items}

    out += ["", "| ID | 파일 | 변경 | 귀속 | 턴 | +/- |", "| --- | --- | --- | --- | --- | --- |"]
    for label, path, kinds, attribution, turns_text, added, removed, *_ in items:
        out.append(f"| {label} | {path} | {kinds} | {attribution} | {turns_text} | +{added}/-{removed} |")
    if len(full) < len(items):
        out += ["", f"전체 diff가 {DIFF_BUDGET // 1000}KB를 넘어, 변경이 큰 파일 {TOP_FILES}개만 전문을 넣었다. "
                    "나머지는 위 표의 stat만 있다 (필요하면 Read로 현재 파일을 읽을 것)."]
    for label, path, kinds, attribution, turns_text, added, removed, patch, _ in items:
        if label not in full:
            continue
        out += ["", f"### [{label}] {path} ({kinds} · {attribution} · 턴 {turns_text})"]
        out.append(_fence(_clip(patch or "(patch 없음)", MAX_PATCH), "diff"))
    return out


# ---------- claude -p ----------

def build_prompt() -> str:
    template = PROMPT_TEMPLATE.read_text(encoding="utf-8")
    return template.replace("{{schema}}", json.dumps(prompt_schema(), ensure_ascii=False, indent=2))


def claude_command() -> list[str]:
    exe = shutil.which("claude") or "claude"
    return [exe, "-p", "--model", NOTE_MODEL, "--output-format", "json",
            "--tools", READONLY_TOOLS, "--allowedTools", READONLY_TOOLS]


def _spawn(cmd: list[str], *, input: bytes, cwd: str, env: dict, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=input, cwd=cwd, env=env, shell=False, capture_output=True, timeout=timeout)


# claude -p 결과 JSON에서 사용량으로 남기는 키 (v1.13). 노트 텍스트(result)와 세션·계정 정보는 넣지 않는다
USAGE_KEYS = ("usage", "modelUsage", "total_cost_usd", "duration_ms", "duration_api_ms", "num_turns", "subtype",
              "is_error", "stop_reason")


def run_claude(prompt: str, cwd: str, attempts: list[dict] | None = None) -> str:
    """claude -p를 프롬프트(stdin)로 한 번 실행하고 result 텍스트를 돌려준다.

    attempts: 결과 JSON을 받으면 성공·실패와 상관없이 사용량 키만 골라 덧붙인다 (usage.json용).
    """
    env = dict(os.environ, VIBELOG_DISABLE="1")  # 이 세션의 Hook이 수집하지 않게 (PRD 7장 재귀 수집 방지)
    try:
        proc = _spawn(claude_command(), input=prompt.encode("utf-8"), cwd=cwd, env=env, timeout=CLAUDE_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ClaudeError(f"claude -p 실행 실패: {e}") from e
    stdout = (proc.stdout or b"").decode("utf-8", "replace")
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError:
        detail = stdout.strip() or (proc.stderr or b"").decode("utf-8", "replace").strip()
        raise ClaudeError(f"claude -p 출력이 JSON이 아님 (종료 코드 {proc.returncode}): {_clip(detail, 300)}") from None
    if attempts is not None and isinstance(envelope, dict):
        attempts.append({key: envelope[key] for key in USAGE_KEYS if key in envelope})
    result = envelope.get("result") if isinstance(envelope, dict) else None
    if proc.returncode != 0 or not isinstance(envelope, dict) or envelope.get("is_error") \
            or envelope.get("subtype") != "success" or not isinstance(result, str):
        subtype = envelope.get("subtype") if isinstance(envelope, dict) else None
        raise ClaudeError(f"claude -p 오류 (종료 코드 {proc.returncode}, {subtype}): {_clip(str(result), 300)}")
    return result


def parse(text: str) -> Note:
    """모델 출력에서 JSON 객체 하나를 꺼내 스키마로 검사한다. 문자열 값은 마스킹한다."""
    s = text.strip()
    fenced = re.search(r"```(?:json)?\s*\n(.*?)```", s, re.S)
    if fenced:
        s = fenced.group(1)
    start = s.find("{")
    if start < 0:
        raise ValueError(f"출력에 JSON 객체가 없음: {_clip(text, 200)}")
    data, _ = json.JSONDecoder().raw_decode(s, start)  # 첫 객체만 읽는다. 뒤에 붙은 설명은 버린다
    if not isinstance(data, dict):
        raise ValueError("출력이 JSON 객체가 아님")
    return Note.model_validate(redact.mask(data))


def retry_prompt(stdin: str, error: str, broken: str | None) -> str:
    """재시도 입력. broken: JSON 문법만 깨진 출력 (마스킹 후). 있으면 자료 없이 이것만 보내 문법을 고치게 한다.

    2026-12-18 실사용에서 전체를 다시 시켰더니 내용이 1/4로 줄어든 노트가 나왔다 (v1.14).
    """
    if broken is not None:
        return (f"아래 JSON은 문법이 깨져 읽을 수 없다: {_clip(error, 500)}\n"
                "문법만 고쳐 JSON 객체 하나로 다시 출력하라. 내용은 줄이거나 바꾸거나 더하지 말고 모든 항목을 그대로 옮긴다. "
                "아래 스키마에 없는 키만 지운다. 도구는 쓰지 말고, 앞뒤 설명이나 코드 블록 표시도 붙이지 않는다.\n\n"
                f"스키마:\n{json.dumps(prompt_schema(), ensure_ascii=False)}\n\n깨진 JSON:\n{broken}")
    return (f"{stdin}\n\n---\n이전 출력이 다음 이유로 거부됐다: {_clip(error, 500)}\n"
            "위 내용 규칙을 그대로 지켜 노트 전체를 처음부터 다시 써라. 분량이나 항목을 줄이지 말고, "
            "스키마에 맞는 JSON 객체 하나만 출력하라.")


# ---------- 검사 ----------

def _ordinal(label: str) -> int:
    """E 근거 ID의 번호. 자료에 시간순으로 붙였으므로 번호가 크면 나중 일이다."""
    return int(label[1:])


def _command_log(label: str, ref: Ref, with_output: bool) -> CommandLog:
    return CommandLog(ref=label, command=redact.mask_text(ref.command),
                      output=redact.mask_text(ref.output) if with_output else "")


def check_troubleshooting(items: list[Issue], material: Material) -> list[Issue]:
    """실패 명령이 없는 항목은 버리고, 해결 여부는 마지막 실패 뒤의 성공 명령으로 정한다 (PRD 7장 "트러블슈팅")."""
    def commands(refs: list[str], outcome: str) -> list[str]:
        unique = dict.fromkeys(str(r).strip() for r in refs)
        return [r for r in unique if r in material.refs and material.refs[r].outcome == outcome]

    kept = []
    for item in items:
        item.failure_refs = commands(item.failure_refs, "실패")
        if not item.failure_refs:
            continue
        last = max(_ordinal(r) for r in item.failure_refs)
        item.fixed_refs = [r for r in commands(item.fixed_refs, "성공") if _ordinal(r) > last]
        item.status = "해결" if item.fixed_refs else "미해결"
        item.failures = [_command_log(r, material.refs[r], True) for r in item.failure_refs]
        item.fixed = [_command_log(r, material.refs[r], False) for r in item.fixed_refs]
        kept.append(item)
    return kept


def check(note: Note, material: Material) -> Note:
    """근거 없는 주장 → 추론, 검증 상태 → 테스트 로그 기준 (PRD 7장 5단계)."""
    note.troubleshooting = check_troubleshooting(note.troubleshooting, material)
    for _, claim in note.claims():
        cited = list(dict.fromkeys(str(r).strip() for r in claim.evidence_refs))
        valid = [r for r in cited if r in material.refs]
        claim.inferred = not valid or len(valid) != len(cited)
        claim.evidence_refs = valid

    v = note.verification
    if not material.tests:
        status, detail, cited = "미실행", "이 범위에는 테스트 실행 기록이 없습니다.", []
    else:
        last = material.tests[-1]
        passed = bool(material.refs[last].test)
        status = "실행" if passed else "실패"
        cited = [r for r in v.evidence_refs if r in material.tests and r != last] + [last]
        detail = v.detail if v.status == status else \
            f"마지막 테스트 실행({last})이 {'통과' if passed else '실패'}했습니다."
    v.status, v.detail, v.evidence_refs, v.inferred = status, detail, cited, False

    if not material.questions:  # 질문 없는 범위는 채점하지 않는다
        note.prompt_review = None
    if pr := note.prompt_review:
        given = {}
        for item in pr.rubric:
            item.score = max(0, min(MAX_CRITERION, item.score))
            given.setdefault(item.criterion, item)
        pr.rubric = [given.get(c) or RubricItem(criterion=c, score=0, comment="평가 없음", inferred=True)
                     for c in CRITERIA]
        pr.total = sum(item.score for item in pr.rubric)
    return note


# ---------- Markdown ----------

def _refs(claim: Claim) -> str:
    """근거 ID는 노트에 보이지 않는다(근거 연결은 note_evidence에 남는다). 근거가 없는 주장만 "추론"으로 표시한다."""
    return " *(추론)*" if claim.inferred else ""


def render(note: Note, material: Material, note_id: str, project_name: str) -> str:
    created = datetime.now().strftime("%Y-%m-%d %H:%M")
    out = [f"# {note.title}", "",
           f"> 프로젝트 {project_name} · {material.scope_text} · 도구 {material.tool} · 검증 {note.verification.status}"
           f" · 생성 {created} · VibeLog ID `{note_id}`"]
    if material.tool == "Codex":
        out.append("> 근거 수준: Codex가 apply_patch로 고친 파일은 패치로 확인했고(AI가 수정), "
                   "셸 명령으로 바뀐 파일은 Git diff로만 확인했습니다(이 작업 중 변경).")
    if material.limited:
        out.append("> 코드 근거 제한: Git 스냅샷이 없는 턴은 도구 입력으로만 파일 변경을 확인했습니다.")
    out += ["", "## 내 메모", "", "", f"## {AI_TITLE}", ""]

    out += ["### 요약", "", note.summary.text + _refs(note.summary), "",
            f"**목표:** {note.goal.text}{_refs(note.goal)}", ""]

    out += ["### 내가 한 질문", ""]
    for label, ordinal, question, before in material.questions:
        out.append(f"- **턴 {ordinal}**")
        if before:
            out.append(f"  - {material.tool}: {' '.join(before[1].split())}")
        out.append(f"  - 나: {_clip(' '.join(question.split()), 300)}")
    out += ["- (없음)"] if not material.questions else []
    out.append("")

    out += ["### 작업 흐름", ""]
    for i, step in enumerate(note.timeline, 1):
        out.append(f"{i}. {step.text}{_refs(step)}")
    out += ["- (없음)"] if not note.timeline else []
    out.append("")

    out += ["### 변경 파일", ""]
    for c in note.changes:
        out += [f"- **`{c.file}`** — {c.what}{_refs(c)}", f"  - 왜: {c.why}"]
    out += ["- (없음)"] if not note.changes else []
    out.append("")

    out += ["### 구조와 데이터 흐름", "", note.architecture.text + _refs(note.architecture), ""]

    out += ["### 핵심 코드", ""]
    for k in note.key_code:
        out += [f"#### `{k.file}`{_refs(k)}", "", k.explanation, "", _fence(k.code), ""]
    if not note.key_code:
        out += ["- (없음)", ""]

    out += ["### 결정과 이유", ""]
    for d in note.decisions:
        out += [f"- **{d.decision}**{_refs(d)}", f"  - 이유: {d.reason}"]
        if d.rejected:
            out.append(f"  - 버린 대안: {d.rejected}")
    out += ["- (없음)"] if not note.decisions else []
    out.append("")

    out += ["### 시도와 실패", ""]
    for m in note.mistakes:
        out += [f"- **시도:** {m.attempt}{_refs(m)}", f"  - 실패: {m.failure}"]
        if m.resolution:
            out.append(f"  - 해결: {m.resolution}")
    out += ["- (없음)"] if not note.mistakes else []
    out.append("")

    out += ["### 트러블슈팅", ""]
    for item in note.troubleshooting:
        out += issue_lines(item, compact=True)
    if not note.troubleshooting:
        out += ["- (없음)", ""]

    v = note.verification
    out += ["### 검증", "", f"**{v.status}** — {v.detail}{_refs(v)}", ""]

    out += ["### 남은 일", ""]
    out += [f"- {s.text}{_refs(s)}" for s in note.next_steps] or ["- (없음)"]
    out.append("")

    out += ["### 프롬프트 점수", ""]
    if pr := note.prompt_review:
        out += [f"**{pr.total} / 100**", ""]
        out += [f"- **{r.criterion}** {r.score}/{MAX_CRITERION} — {r.comment}{_refs(r)}" for r in pr.rubric]
        out += ["", "**잘한 점**", ""]
        out += [f"- {s.text}{_refs(s)}" for s in pr.strengths] or ["- (없음)"]
        out += ["", "**개선할 점**", ""]
        for imp in pr.improvements:
            out += [f"- {imp.issue}{_refs(imp)}", f"  - 이렇게: {imp.suggestion}"]
        out += ["- (없음)"] if not pr.improvements else []
        if pr.better_prompt.strip():
            out += ["", "**다시 쓴 예시 프롬프트**", "", _fence(pr.better_prompt.strip())]
    else:
        out.append("- (채점 없음)")
    out.append("")
    return redact.mask_text("\n".join(out) + "\n")


def _command_block(logs: list[CommandLog]) -> list[str]:
    text = "\n\n".join(f"$ {log.command}" + (f"\n{log.output}" if log.output else "") for log in logs)
    return [_fence(text), ""] if text else []


def issue_lines(item: Issue, compact: bool) -> list[str]:
    """트러블슈팅 항목 하나. compact면 노트 본문용(#### 제목 + 목록), 아니면 Troubleshooting 페이지 본문용."""
    fixed = " (고친 뒤 명령 성공)" if item.fixed_refs else ""
    resolution = (item.resolution.strip() or "(아직 못 풀었음)") + fixed
    if compact:
        return [f"#### {item.title} — {item.status}{_refs(item)}", "",
                f"- 증상: {item.symptom}", f"- 원인: {item.cause}", f"- 해결: {resolution}",
                "- 실패한 명령:", "", *_command_block(item.failures)]
    return ["### 증상", "", item.symptom, "", "### 실패한 명령", "", *_command_block(item.failures),
            "### 원인", "", item.cause + _refs(item), "", "### 해결", "", resolution, "", *_command_block(item.fixed)]


def render_issue_page(body: dict) -> str:
    """troubleshooting 행의 body_json으로 Troubleshooting 페이지의 토글 안 Markdown을 만든다."""
    item = Issue.model_validate(body["issue"])
    out = [f"> 상태 {item.status} · 노트 「{body['note_title']}」 · 도구 {body.get('tool', 'Claude')}", ""]
    out += issue_lines(item, compact=False)
    return redact.mask_text("\n".join(out) + "\n")


def render_stored(row: sqlite3.Row, project_name: str) -> str:
    """notes 행의 body_json으로 Markdown을 다시 만든다. 게시도 render를 거쳐 같은 구성·같은 마스킹을 쓴다."""
    body = json.loads(row["body_json"])
    material = Material(
        context="", tests=[], scope_text=body["scope_text"], limited=body["limited"], tool=body.get("tool", "Claude"),
        refs={label: Ref(r["type"], r["id"], r["desc"]) for label, r in body["refs"].items()},
        questions=[(q["ref"], q["turn"], q["text"], (q["before"]["ref"], q["before"]["text"]) if q["before"] else None)
                   for q in body["questions"]])
    return render(Note.model_validate(body["note"]), material, row["id"], project_name)


# ---------- 생성과 저장 ----------

def notes_dir() -> Path:
    return db.home() / "notes"


def _claim_text(claim: Claim) -> str:
    for attr in ("text", "what", "decision", "explanation", "failure", "detail", "title"):
        value = getattr(claim, attr, None)
        if isinstance(value, str):
            return value
    return ""


def generate(conn, note_id: str, progress=lambda message: None, allow_large: bool = False) -> Path:
    """노트 하나를 만든다. 실패하면 notes.error에 남기고 NoteFailed. 각 단계는 바로 커밋한다.

    progress(message): claude -p는 몇 분 걸리고 그동안 출력이 없으므로, 호출 전과 재시도 때 알린다.
    """
    row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (row["project_id"],)).fetchone()
    scope = json.loads(row["scope_json"])
    if scope["kind"] == "session":  # 이어하기로 턴이 늘었을 수 있다
        scope["turn_ids"] = _session_turns(conn, scope["session_id"])

    material = gather(conn, project, scope)
    prompt = build_prompt()
    work = db.home() / "tmp" / f"note-{note_id}"
    work.mkdir(parents=True, exist_ok=True)
    usage_path = work / "usage.json"
    rejected_path = work / "rejected.json"
    for path in (usage_path, rejected_path):  # 지난 실행의 기록은 새 context.md와 짝이 맞지 않는다
        path.unlink(missing_ok=True)
    (work / "context.md").write_text(material.context, encoding="utf-8")
    (work / "prompt.md").write_text(prompt, encoding="utf-8")

    stdin = f"{prompt}\n\n{material.context}"
    size_kb = len(stdin.encode("utf-8")) / 1000
    if size_kb * 1000 > MAX_INPUT_BYTES and not allow_large:
        if row["body_json"] is None:  # 아직 내용이 없는 노트는 지운다. 남기면 매번 실패 재시도로 다시 걸린다
            with conn:
                conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        raise NoteTooLarge(f"자료 {size_kb:,.0f}KB가 기준 {MAX_INPUT_BYTES // 1000}KB를 넘어 만들지 않았습니다. "
                           "사용량을 많이 씁니다. 그래도 만들려면 같은 명령에 --allow-large를 붙이세요")
    note, errors, attempts, rejected, text = None, [], [], [], stdin
    for _ in range(2):  # 실패하면 1회 재시도
        if errors:
            progress(f"{material.scope_text}: 실패해서 1회 재시도합니다 ({_clip(errors[-1], 150)})")
        else:
            progress(f"{material.scope_text}: claude -p로 생성 중… (자료 {size_kb:.0f}KB, 보통 1~5분, 최대 "
                     f"{CLAUDE_TIMEOUT_S // 60}분)")
        output = None
        try:
            output = run_claude(text, project["root_path"], attempts)
            parsed = parse(output)
            if material.questions and parsed.prompt_review is None:  # 스키마에서는 선택: 채점이 없는 예전 노트도 읽는다
                raise ValueError("prompt_review(프롬프트 채점)가 빠짐")
            note = parsed
            break
        except (ClaudeError, ValueError, ValidationError) as e:
            errors.append(str(e))
            masked = None if output is None else redact.mask_text(output)
            rejected.append({"error": redact.mask_text(str(e)), "output": masked})
            text = retry_prompt(stdin, str(e), masked if isinstance(e, json.JSONDecodeError) else None)
    if rejected:  # 성공하면 notes.error가 지워지므로 왜 재시도했는지 여기 남긴다 (v1.14)
        rejected_path.write_text(json.dumps(rejected, ensure_ascii=False, indent=2), encoding="utf-8")
    if attempts:  # 시도마다 한 항목 (v1.13). 재시도는 사용량이 두 배라 따로 보이게 한다
        usage_path.write_text(json.dumps(attempts, ensure_ascii=False, indent=2), encoding="utf-8")
    if note is None:
        with conn:
            conn.execute("UPDATE notes SET error = ?, updated_at = ? WHERE id = ?",
                         (_clip(errors[-1], 2000), db.now(), note_id))
        raise NoteFailed(_clip(errors[-1], 300))

    note = check(note, material)
    body = {
        "note": note.model_dump(),
        "refs": {label: {"type": r.type, "id": r.id, "desc": r.desc} for label, r in material.refs.items()},
        "scope_text": material.scope_text,
        "limited": material.limited,
        "tool": material.tool,
        "questions": [{"ref": label, "turn": ordinal, "text": q,
                       "before": {"ref": before[0], "text": before[1]} if before else None}
                      for label, ordinal, q, before in material.questions],
    }
    body_json = json.dumps(body, ensure_ascii=False)
    markdown = render(note, material, note_id, project["name"])
    path = notes_dir() / f"{note_id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown, encoding="utf-8")

    with conn:
        conn.execute(  # scope_json: 실제로 자료에 넣은 턴 (세션 노트는 생성 직전에 다시 모았다. 새 턴 판단의 기준)
            "UPDATE notes SET body_json = ?, content_hash = ?, scope_json = ?, error = NULL, updated_at = ?,"
            " status = CASE status WHEN 'pending' THEN 'draft' ELSE status END WHERE id = ?",
            (body_json, hashlib.sha256(body_json.encode("utf-8")).hexdigest(), json.dumps(scope, ensure_ascii=False),
             db.now(), note_id))
        conn.execute("DELETE FROM note_evidence WHERE note_id = ?", (note_id,))
        conn.executemany(
            "INSERT INTO note_evidence (note_id, ref_id, ref_type, claim) VALUES (?, ?, ?, ?)",
            [(note_id, material.refs[r].id, material.refs[r].type, f"{name}: {_clip(_claim_text(c), 200)}")
             for name, c in note.claims() for r in _claim_refs(c)])
        save_troubleshooting(conn, note_id, row["project_id"], note, material)
    return path


def _claim_refs(claim: Claim) -> list[str]:
    if isinstance(claim, Issue):
        return list(dict.fromkeys([*claim.evidence_refs, *claim.failure_refs, *claim.fixed_refs]))
    return claim.evidence_refs


def save_troubleshooting(conn, note_id: str, project_id: str, note: Note, material: Material) -> None:
    """노트의 트러블슈팅 항목을 (note_id, position)으로 고쳐 쓴다.

    다시 만든 노트에서 빠진 항목은 Notion 페이지가 없으면 지우고, 있으면 removed로 두어 다음 게시가 휴지통으로 보낸다.
    """
    existing = {r["position"]: r for r in conn.execute("SELECT * FROM troubleshooting WHERE note_id = ?", (note_id,))}
    for position, item in enumerate(note.troubleshooting):
        refs = {r: material.refs[r].desc for r in _claim_refs(item)}
        body_json = json.dumps({"issue": item.model_dump(), "note_title": note.title, "tool": material.tool,
                                "refs": refs}, ensure_ascii=False)
        digest = hashlib.sha256(body_json.encode("utf-8")).hexdigest()
        if position in existing:
            conn.execute("UPDATE troubleshooting SET status = ?, body_json = ?, content_hash = ?, removed = 0,"
                         " updated_at = ? WHERE id = ?",
                         (item.status, body_json, digest, db.now(), existing[position]["id"]))
        else:
            conn.execute("INSERT INTO troubleshooting (id, note_id, project_id, position, status, body_json,"
                         " content_hash, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (db.new_id(), note_id, project_id, position, item.status, body_json, digest,
                          db.now(), db.now()))
    for position, r in existing.items():
        if position < len(note.troubleshooting):
            continue
        if r["notion_page_id"]:
            conn.execute("UPDATE troubleshooting SET removed = 1, updated_at = ? WHERE id = ?", (db.now(), r["id"]))
        else:
            conn.execute("DELETE FROM troubleshooting WHERE id = ?", (r["id"],))


def run(session: str | None = None, commit: str | None = None, since: str | None = None,
        cwd: Path | None = None, progress=lambda message: None, force: bool = False, allow_large: bool = False) -> Report:
    """`vibelog note` 본체. 범위를 못 정하면 ScopeError. progress는 진행 상황 한 줄씩 (generate 참고).

    Published 노트는 force일 때만 다시 만든다 (PRD 9장).
    """
    from vibelog import ingest

    ingest.run_once()
    report = Report()
    conn = db.connect()
    try:
        with conn:
            if session:
                plans = [plan_session(conn, session)]
            elif commit:
                plans = [plan_commit(conn, commit, cwd or Path.cwd())]
            elif since:
                plans = plan_since(conn, since)
            else:
                plans, report.skipped = plan_default(conn)
            if not force:
                approved = [p for p in plans if (n := _existing_note(conn, p)) and n["status"] == "published"]
                report.skipped += [f"{scope_text(conn, p.scope)} (Published 노트. 다시 만들려면 --force)" for p in approved]
                plans = [p for p in plans if p not in approved]
            pending = [r["id"] for r in conn.execute("SELECT id FROM notes WHERE status = 'pending' ORDER BY created_at")]
            planned = [_open_note(conn, p) for p in plans]
        todo = list(dict.fromkeys(pending + planned))
        retry = len([n for n in todo if n in pending])
        if todo:
            progress(f"노트 {len(todo)}개를 만듭니다" + (f" (지난번 실패 {retry}개 포함)" if retry else ""))
        for note_id in todo:
            row = conn.execute("SELECT scope_json FROM notes WHERE id = ?", (note_id,)).fetchone()
            label = scope_text(conn, json.loads(row["scope_json"]))
            try:
                report.created.append((label, generate(conn, note_id, progress, allow_large)))
            except NoteTooLarge as e:
                report.skipped.append(f"{label}: {e}")
            except NoteFailed as e:
                report.failed.append((label, str(e)))
    finally:
        conn.close()
    return report
