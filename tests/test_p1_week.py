"""P1 인수 테스트: 주간 회고 (PRD v1.7 2장 "주간 회고", 12장 (P1) week 항목).

테스트가 전제하는 구현 계약:
- `vibelog week [--last]`. 로컬 DB만 읽는다. 한 주는 로컬 시각 월~일.
- 출력:
  `승인: <그 주 Published 수>/3`
  `최근 4주 (월요일 기준): <MM-DD> <n>개 · …` (오래된 주부터, 마지막이 보는 주)
  `목표 연속 달성: <n>주`
  `정리할 Draft <n>개` / `노트가 없는 세션 <n>개` / `미해결 트러블슈팅 <n>개` 제목 줄과, 그 아래 들여 쓴 항목 줄.
  항목이 없으면 `정리할 Draft 없음`처럼 한 줄.
- 승인 수는 notes.created_at(로컬 날짜)이 속한 주로 센다.

세션은 실제 Hook fixture(세션 afa7e60d, 284662ec)로 만든다. 주를 옮길 때만 DB의 시각·상태 컬럼을 고친다.
실제 `claude -p`와 Notion은 호출하지 않는다.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone

import httpx

from conftest import cli, db, ingest
from test_m2_snapshot import hook
from test_m3_note import Q_END, Q_STOP, Q_UPS, note_json, t1_session
from test_p1_search import SECOND
from test_p1_troubleshooting import issue, ts_session, use_claude, with_issues
from test_m4_notion import api, hub, note_mod  # noqa: F401 (pytest fixture)

TITLE = "PRD를 docs로 옮기고 단계 갱신"
ISSUE = "httpx가 없어 테스트 수집 실패"
DRAFTS, SESSIONS, ISSUES = "정리할 Draft", "노트가 없는 세션", "미해결 트러블슈팅"


# ---------- 시각 ----------

def monday(offset: int = 0) -> date:
    today = date.today()
    return today - timedelta(days=today.weekday()) + timedelta(weeks=offset)


def at(offset: int = 0, day: int = 0, clock: time = time(12)) -> str:
    """offset주 뒤(음수면 전) 주의 day번째 요일(0=월), 로컬 시각 clock을 DB 형식(UTC)으로."""
    local = datetime.combine(monday(offset) + timedelta(days=day), clock).astimezone()
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- DB 고치기 ----------

def execute(home, sql: str, *args) -> None:
    conn = db(home)
    with conn:
        conn.execute(sql, args)
    conn.close()


def one_note(tmp_path, monkeypatch, note_mod) -> None:
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)
    cli("note")


def copy_note(home, status: str, created: str, title: str = TITLE) -> None:
    """만들어 둔 노트를 다른 주·상태로 복사한다 (범위는 since로 바꿔 세션 노트와 겹치지 않게)."""
    conn = db(home)
    src = conn.execute("SELECT * FROM notes ORDER BY created_at LIMIT 1").fetchone()
    count = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    body = json.loads(src["body_json"])
    body["note"]["title"] = title
    with conn:
        conn.execute(
            "INSERT INTO notes (id, project_id, scope_json, body_json, status, content_hash, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (f"copy{count:03d}", src["project_id"], json.dumps({"kind": "since", "since": "1d", "turn_ids": []}),
             json.dumps(body, ensure_ascii=False), status, src["content_hash"], created, created))
    conn.close()


# ---------- 출력 읽기 ----------

def approved(output: str) -> str:
    return re.search(r"승인: (\d+/\d+)", output).group(1)


def recent(output: str) -> list[tuple[str, int]]:
    line = next(l for l in output.splitlines() if l.startswith("최근 4주"))
    return [(d, int(n)) for d, n in re.findall(r"(\d\d-\d\d) (\d+)개", line)]


def streak(output: str) -> int:
    return int(re.search(r"목표 연속 달성: (\d+)주", output).group(1))


def section(output: str, header: str) -> list[str]:
    """제목 줄 아래의 들여 쓴 항목 줄."""
    lines = output.splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith(header))
    items = []
    for line in lines[start + 1:]:
        if not line.startswith(" "):
            break
        items.append(line)
    return items


def header(output: str, name: str) -> str:
    return next(l for l in output.splitlines() if l.startswith(name))


# PRD 12 (P1): 월~일 주마다 그 주에 만든 노트 중 Published 수, 최근 4주, 목표 연속 달성 주 수. --last는 지난 주.
def test_week_counts_published_notes_per_week(home, tmp_path, monkeypatch, note_mod):
    one_note(tmp_path, monkeypatch, note_mod)
    execute(home, "UPDATE notes SET status = 'published', created_at = ?", at(0))
    for day in (0, 3, 6):                       # 지난 주: 월요일 0시와 일요일 밤도 그 주
        clock = {0: time(0, 0, 1), 6: time(23, 59)}.get(day, time(12))
        copy_note(home, "published", at(-1, day, clock))
    for day in (1, 2, 3):
        copy_note(home, "published", at(-2, day))
    copy_note(home, "published", at(-3, 0))
    copy_note(home, "published", at(-3, 1))
    copy_note(home, "draft", at(-3, 2))         # Draft는 승인 수에 들어가지 않는다

    this = cli("week").output
    assert approved(this) == "1/3"
    assert recent(this) == [(f"{monday(o):%m-%d}", n) for o, n in ((-3, 2), (-2, 3), (-1, 3), (0, 1))]
    assert streak(this) == 2                    # 이번 주는 진행 중이라 지난 주부터 센다

    last = cli("week", "--last").output
    assert approved(last) == "3/3"
    assert recent(last) == [(f"{monday(o):%m-%d}", n) for o, n in ((-4, 0), (-3, 2), (-2, 3), (-1, 3))]
    assert streak(last) == 2

    copy_note(home, "published", at(0, 0))
    copy_note(home, "published", at(0, 0))
    this = cli("week").output
    assert approved(this) == "3/3"
    assert streak(this) == 3                    # 이번 주가 목표를 채우면 이번 주부터


# PRD 12 (P1): Draft 전부와 미해결 트러블슈팅 전부. Published 노트와 해결·빠진 항목은 보여주지 않는다.
def test_week_lists_all_drafts_and_unresolved_issues(home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path, fixed=False)
    use_claude(monkeypatch, note_mod, with_issues(issue, lambda p: issue(p, title=SECOND)))
    cli("note")
    copy_note(home, "draft", at(-5), title="오래된 Draft")
    copy_note(home, "published", at(-1), title="승인한 노트")

    for args in ((), ("--last",)):              # 주와 상관없이 전부
        output = cli("week", *args).output
        drafts = section(output, DRAFTS)
        assert header(output, DRAFTS) == f"{DRAFTS} 2개"
        assert "오래된 Draft" in drafts[0] and TITLE in drafts[1]      # 오래된 순
        assert f"{monday(-5):%m-%d}" in drafts[0] and "proj" in drafts[0]
        assert "승인한 노트" not in output
        issues = section(output, ISSUES)
        assert header(output, ISSUES) == f"{ISSUES} 2개"
        assert ISSUE in issues[0] and SECOND in issues[1] and "proj" in issues[0]

    execute(home, "UPDATE troubleshooting SET status = '해결' WHERE position = 0")
    execute(home, "UPDATE troubleshooting SET removed = 1 WHERE position = 1")
    execute(home, "UPDATE notes SET status = 'published'")
    output = cli("week").output
    assert header(output, DRAFTS) == f"{DRAFTS} 없음"
    assert header(output, ISSUES) == f"{ISSUES} 없음"
    assert ISSUE not in output and SECOND not in output and TITLE not in output


# PRD 12 (P1): 그 주에 시작한 세션 중 노트가 없는 것. 변경 파일 0개이고 턴 3개 미만인 세션은 뺀다.
def test_week_lists_sessions_without_notes(home, tmp_path, monkeypatch, note_mod):
    proj = t1_session(tmp_path)
    for name in (Q_UPS, Q_STOP, Q_END):         # 세션 284662ec: "안녕" 한 턴, 변경 없음
        hook(name, proj)
    ingest()

    output = cli("week").output
    assert header(output, SESSIONS).startswith(f"{SESSIONS} 1개")
    (line,) = section(output, SESSIONS)
    assert "afa7e60d" in line and "proj" in line
    assert "284662ec" not in output
    assert header(cli("week", "--last").output, SESSIONS) == f"{SESSIONS} 없음"

    execute(home, "UPDATE sessions SET started_at = ?", at(-1, 6))
    assert header(cli("week").output, SESSIONS) == f"{SESSIONS} 없음"
    assert "afa7e60d" in section(cli("week", "--last").output, SESSIONS)[0]

    use_claude(monkeypatch, note_mod, note_json)
    cli("note", "--session", "afa7e60d")
    output = cli("week", "--last").output
    assert header(output, SESSIONS) == f"{SESSIONS} 없음"
    assert TITLE in section(output, DRAFTS)[0]


def test_week_lists_session_whose_note_failed(home, tmp_path, monkeypatch, note_mod):
    """생성에 실패해 대기 중(pending)인 노트는 읽을 노트가 아니다."""
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, "JSON이 아님")
    cli("note")

    output = cli("week").output
    assert "afa7e60d" in section(output, SESSIONS)[0]
    assert header(output, DRAFTS) == f"{DRAFTS} 없음"


# PRD 12 (P1): Notion 설정 없이 동작하고 외부로 요청을 보내지 않는다.
def test_week_works_offline_without_notion(home, tmp_path, monkeypatch, note_mod):
    one_note(tmp_path, monkeypatch, note_mod)
    from vibelog import notion

    def no_network(*args, **kwargs):
        raise AssertionError("week는 외부로 요청을 보내지 않는다")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(notion, "client", no_network)
    monkeypatch.setattr(note_mod, "_spawn", no_network)

    output = cli("week").output
    assert approved(output) == "0/3"
    assert TITLE in section(output, DRAFTS)[0]
    assert "마지막 vibelog note/sync" in output  # 승인 상태가 언제 값인지 적는다


def test_week_shows_notion_links(hub, home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path, fixed=False)
    use_claude(monkeypatch, note_mod, with_issues(issue))
    cli("note")
    conn = db(home)
    note_page = conn.execute("SELECT notion_page_id FROM notes").fetchone()[0]
    issue_page = conn.execute("SELECT notion_page_id FROM troubleshooting").fetchone()[0]
    conn.close()

    output = cli("week").output
    assert f"https://www.notion.so/{note_page.replace('-', '')}" in "\n".join(section(output, DRAFTS))
    assert f"https://www.notion.so/{issue_page.replace('-', '')}" in "\n".join(section(output, ISSUES))


def test_week_with_empty_db(home):
    output = cli("week").output
    assert approved(output) == "0/3" and streak(output) == 0
    assert [n for _, n in recent(output)] == [0, 0, 0, 0]
    for name in (DRAFTS, SESSIONS, ISSUES):
        assert header(output, name) == f"{name} 없음"
