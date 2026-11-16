"""P1 인수 테스트: 트러블슈팅 검색 (PRD v1.6 9장 "트러블슈팅 검색", 12장 (P1) search 항목).

테스트가 전제하는 구현 계약:
- `vibelog search <검색어…> [--project 이름] [--limit N]`. 로컬 troubleshooting 테이블만 읽는다.
- 항목마다 첫 줄: `<MM-DD>  <프로젝트>  <해결|미해결>  <제목>`. 이어서 원인, 해결, 노트 제목, (게시됐으면) Notion 링크.
- 찾은 것이 없으면 "찾지 못했습니다"를 출력하고 exit 0.

입력은 test_p1_troubleshooting과 같다 (세션 afa7e60d 턴 1 + 실패·성공한 pytest).
"""

from __future__ import annotations

import httpx
import pytest

from conftest import cli, db, make_repo
from test_p1_troubleshooting import issue, rows, ts_session, use_claude, with_issues
from test_m4_notion import api, hub, note_mod  # noqa: F401 (pytest fixture)

SECOND = "pyproject에 빠진 의존성"


def two_entries(tmp_path, monkeypatch, note_mod) -> None:
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(
        issue, lambda p: issue(p, title=SECOND, cause="uv.lock이 오래됐다", resolution="uv lock --upgrade")))
    cli("note")


def titles(output: str) -> list[str]:
    """결과 첫 줄(날짜로 시작)에서 제목만."""
    return [line.split("  ", 3)[3] for line in output.splitlines() if line[:2].isdigit() and line[2] == "-"]


def set_row(home, position: int, **values) -> None:
    conn = db(home)
    with conn:
        for column, value in values.items():
            conn.execute(f"UPDATE troubleshooting SET {column} = ? WHERE position = ?", (value, position))
    conn.close()


# PRD 12 (P1): 오류 출력에만 있는 문구로도 찾는다.
def test_search_finds_entry_by_error_output(home, tmp_path, monkeypatch, note_mod):
    two_entries(tmp_path, monkeypatch, note_mod)

    result = cli("search", "No module named")

    assert titles(result.output) == [SECOND, "httpx가 없어 테스트 수집 실패"]
    first = result.output.splitlines()[0]
    assert "proj" in first and "해결" in first
    assert "원인: 개발 의존성에 httpx가 빠져 있었다" in result.output
    assert "해결: pyproject.toml에 httpx를 넣고 uv sync" in result.output
    assert "PRD를 docs로 옮기고 단계 갱신" in result.output  # 노트 제목


# PRD 12 (P1): 여러 검색어는 모두 들어간 항목만, 대소문자 구분 없이.
def test_search_terms_are_and_and_case_insensitive(home, tmp_path, monkeypatch, note_mod):
    two_entries(tmp_path, monkeypatch, note_mod)

    assert titles(cli("search", "modulenotfounderror", "UV.LOCK").output) == [SECOND]
    assert titles(cli("search", "미해결").output) == []
    assert "찾지 못했습니다" in cli("search", "httpx", "segfault").output


def test_search_matches_status_word(home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path, fixed=False)
    use_claude(monkeypatch, note_mod, with_issues(issue))
    cli("note")

    assert titles(cli("search", "미해결").output) == ["httpx가 없어 테스트 수집 실패"]


# PRD 12 (P1): 최신순, --project, --limit, removed 항목 제외.
def test_search_orders_newest_first_and_limits(home, tmp_path, monkeypatch, note_mod):
    two_entries(tmp_path, monkeypatch, note_mod)
    set_row(home, 0, created_at="2026-11-01T00:00:00Z")
    set_row(home, 1, created_at="2026-11-02T00:00:00Z")

    assert titles(cli("search", "httpx").output) == [SECOND, "httpx가 없어 테스트 수집 실패"]
    assert titles(cli("search", "httpx", "--limit", "1").output) == [SECOND]

    set_row(home, 1, removed=1)
    assert titles(cli("search", "httpx").output) == ["httpx가 없어 테스트 수집 실패"]


def test_search_filters_by_project(home, tmp_path, monkeypatch, note_mod):
    two_entries(tmp_path, monkeypatch, note_mod)
    other = make_repo(tmp_path / "other")
    cli("add", str(other))
    conn = db(home)
    other_id = conn.execute("SELECT id FROM projects WHERE name = 'other'").fetchone()[0]
    conn.close()
    set_row(home, 1, project_id=other_id)

    assert titles(cli("search", "httpx", "--project", "other").output) == [SECOND]
    assert titles(cli("search", "httpx", "--project", "proj").output) == ["httpx가 없어 테스트 수집 실패"]
    assert "찾지 못했습니다" in cli("search", "httpx", "--project", "nope").output


# PRD 12 (P1): Notion 설정 없이 동작하고 외부로 요청을 보내지 않는다.
def test_search_works_offline_without_notion(home, tmp_path, monkeypatch, note_mod):
    two_entries(tmp_path, monkeypatch, note_mod)
    from vibelog import notion

    def no_network(*args, **kwargs):
        raise AssertionError("search는 외부로 요청을 보내지 않는다")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(notion, "client", no_network)
    monkeypatch.setattr(note_mod, "_spawn", no_network)

    assert len(titles(cli("search", "httpx").output)) == 2


def test_search_shows_notion_link_when_published(hub, home, tmp_path, monkeypatch, note_mod):
    two_entries(tmp_path, monkeypatch, note_mod)
    page_id = rows(home)[0]["notion_page_id"]

    assert f"https://www.notion.so/{page_id.replace('-', '')}" in cli("search", "httpx").output


def test_search_without_entries(home):
    assert "찾지 못했습니다" in cli("search", "anything").output


def test_search_requires_a_term(home):
    from typer.testing import CliRunner
    from vibelog.cli import app

    assert CliRunner().invoke(app, ["search"]).exit_code != 0


@pytest.mark.parametrize("query", ["%", "_"])
def test_search_treats_wildcards_literally(home, tmp_path, monkeypatch, note_mod, query):
    two_entries(tmp_path, monkeypatch, note_mod)

    assert "찾지 못했습니다" in cli("search", query).output


# ---------- 터미널 색상 코드 (실사용: Playwright 출력이 ANSI 코드째 저장됨) ----------

ANSI_OUTPUT = ("Error: \x1b[2mexpect(\x1b[22m\x1b[31mreceived\x1b[39m\x1b[2m).\x1b[22mtoBeVisible\x1b[2m()\x1b[22m\n"
               "1 failed")


def ansi_entry(tmp_path, monkeypatch, note_mod) -> None:
    from test_m3_note import bash_event, t1_session

    proj_dir = tmp_path / "a"
    proj_dir.mkdir()
    t1_session(proj_dir, extra=[bash_event(proj_dir / "proj", "npx playwright test", ANSI_OUTPUT, failed=True)])
    use_claude(monkeypatch, note_mod, with_issues(lambda p: issue(p, title="로비 버튼이 안 보임", fixed_refs=[])))
    cli("note")


def test_search_finds_text_split_by_color_codes(home, tmp_path, monkeypatch, note_mod):
    ansi_entry(tmp_path, monkeypatch, note_mod)

    assert titles(cli("search", "expect(received).toBeVisible()").output) == ["로비 버튼이 안 보임"]


def test_search_ignores_color_code_leftovers_in_query(home, tmp_path, monkeypatch, note_mod):
    """Notion·터미널에서 복사하면 ESC는 빠지고 `[2m` 같은 잔해만 남는다. 끝이 잘린 `[2`도 무시한다."""
    ansi_entry(tmp_path, monkeypatch, note_mod)

    assert titles(cli("search", "Error: [2mexpect([2").output) == ["로비 버튼이 안 보임"]
    assert titles(cli("search", "Error:", "[2mexpect([22m[31mreceived").output) == ["로비 버튼이 안 보임"]


def test_search_finds_entries_stored_with_color_codes(home, tmp_path, monkeypatch, note_mod):
    """색상 코드를 지우기 전에 만든 항목(실사용 DB)도 찾는다."""
    import json

    ansi_entry(tmp_path, monkeypatch, note_mod)
    conn = db(home)
    body = json.loads(conn.execute("SELECT body_json FROM troubleshooting").fetchone()[0])
    body["issue"]["failures"][0]["output"] = ANSI_OUTPUT
    with conn:
        conn.execute("UPDATE troubleshooting SET body_json = ?", (json.dumps(body, ensure_ascii=False),))
    conn.close()

    assert titles(cli("search", "Error: [2mexpect([2").output) == ["로비 버튼이 안 보임"]
