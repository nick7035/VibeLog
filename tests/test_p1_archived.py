"""P1 인수 테스트: 보관한 노트 (PRD v1.8 9장 "동기화 규칙"의 보관, 2장 "주간 회고", 12장 (P1) 보관 항목).

테스트가 전제하는 구현 계약:
- notes.archived(0/1). `vibelog sync`가 Notion의 Status Archived와 휴지통을 보고 표시하고, 되돌리면 푼다.
  notes.status(draft/published)는 바꾸지 않는다.
- sync 출력: `상태 반영: <제목>: Archived` / `상태 반영: <제목>: 휴지통`.
- `vibelog week`: 보관한 노트는 정리할 Draft에서, 그 항목은 미해결 트러블슈팅에서 빠진다.
- `vibelog sessions`의 노트 칸은 보관한 노트를 `archived`로 보여준다.

세션은 실제 Hook fixture(세션 afa7e60d)로 만든다. 실제 `claude -p`와 Notion은 호출하지 않는다.
"""

from __future__ import annotations

from test_m3_note import note_json, only_note
from test_m4_notion import api, hub, note_mod, published  # noqa: F401 (pytest fixture)
from test_p1_troubleshooting import issue, ts_session, use_claude, with_issues
from test_p1_week import DRAFTS, ISSUE, ISSUES, SESSIONS, TITLE, header, section

from conftest import cli


def page_gets(hub, page: dict) -> int:
    return sum(1 for method, path, _ in hub.requests if method == "GET" and path == f"/pages/{page['id']}")


# PRD 12 (P1): Status가 Archived면 보관으로 표시하고, 되돌리면 푼다. 승인 상태는 바꾸지 않는다.
def test_sync_marks_archived_status_and_clears_it(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()

    hub.set_status(page, "Published")
    cli("sync")
    hub.set_status(page, "Archived")
    assert f"{TITLE}: Archived" in cli("sync").output
    note = only_note(home)
    assert (note["archived"], note["status"]) == (1, "published")
    assert "동기화할 것이 없습니다" in cli("sync").output  # 같은 상태를 다시 알리지 않는다

    hub.set_status(page, "Draft")
    assert f"{TITLE}: Draft" in cli("sync").output
    note = only_note(home)
    assert (note["archived"], note["status"]) == (0, "draft")


# PRD 12 (P1): 페이지가 휴지통에 있으면 보관으로 표시하고, 복원하면 푼다.
def test_sync_marks_trashed_page_and_clears_it_when_restored(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()

    page["in_trash"] = True
    assert f"{TITLE}: 휴지통" in cli("sync").output
    note = only_note(home)
    assert (note["archived"], note["status"]) == (1, "draft")

    page["in_trash"] = False
    cli("sync")
    assert only_note(home)["archived"] == 0


def test_sync_marks_permanently_deleted_page(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    del hub.pages[page["id"]]

    cli("sync")

    assert only_note(home)["archived"] == 1


# PRD 12 (P1): 이미 보관으로 표시한 노트는 페이지를 다시 조회하지 않는다.
def test_sync_checks_a_trashed_page_only_once(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    page["in_trash"] = True
    cli("sync")
    before = page_gets(hub, page)

    cli("sync")
    cli("sync")

    assert page_gets(hub, page) == before


def test_sync_does_not_check_pages_that_are_listed(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    before = page_gets(hub, page)

    cli("sync")

    assert page_gets(hub, page) == before
    assert only_note(home)["archived"] == 0


def test_publishing_to_a_trashed_page_marks_archived(hub, home, tmp_path, monkeypatch, note_mod):
    """`vibelog note --session`은 게시 전에 상태를 가져오지만, 기본 `vibelog note`의 게시는 가져오기 없이 휴지통을 만난다."""
    from vibelog import notion

    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    page["in_trash"] = True
    from test_p1_week import execute
    execute(home, "UPDATE notes SET synced_hash = NULL")  # 다시 올릴 것이 있는 상태

    notion.run_push()

    assert only_note(home)["archived"] == 1


# PRD 12 (P1): 보관한 노트는 week의 Draft·미해결 항목·노트 없는 세션에 나오지 않는다.
def test_week_leaves_out_archived_notes_and_their_issues(hub, home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path, fixed=False)
    use_claude(monkeypatch, note_mod, with_issues(issue))
    cli("note")
    output = cli("week").output
    assert TITLE in section(output, DRAFTS)[0] and ISSUE in section(output, ISSUES)[0]

    (page,) = hub.note_pages()
    hub.set_status(page, "Archived")
    cli("sync")

    output = cli("week").output
    for name in (DRAFTS, ISSUES, SESSIONS):
        assert header(output, name) == f"{name} 없음"
    assert ISSUE in cli("search", "httpx").output  # 검색은 보관한 노트의 항목도 찾는다

    hub.set_status(page, "Draft")
    cli("sync")
    output = cli("week").output
    assert TITLE in section(output, DRAFTS)[0] and ISSUE in section(output, ISSUES)[0]


def test_sessions_shows_archived_notes(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    hub.set_status(page, "Archived")
    cli("sync")

    line = next(l for l in cli("sessions").output.splitlines() if "afa7e60d" in l)
    assert "archived" in line
