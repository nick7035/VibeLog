"""P1 인수 테스트: Notion에서 고친 노트 제목 (2026-12-01 사용자 요청, PRD v1.9 9장 "동기화 규칙"의 제목).

테스트가 전제하는 구현 계약:
- notes.title: Notion에서 고친 제목. NULL이면 AI가 만든 제목(body_json의 note.title)을 쓴다.
- `vibelog sync`(와 재생성 전 상태 가져오기)가 Dev Notes의 Title이 VibeLog가 보낸 값과 다르면 notes.title에 저장한다.
  출력: `제목 반영: <옛 제목> → <새 제목>`.
- 게시·갱신 때 Title 속성에는 고친 제목을 보낸다 (재생성해도 AI 제목으로 덮어쓰지 않는다).
- `vibelog sessions`, `vibelog week`도 고친 제목을 보여준다.

세션은 실제 Hook fixture(세션 afa7e60d)로 만든다. 실제 `claude -p`와 Notion은 호출하지 않는다.
"""

from __future__ import annotations

from test_m3_note import only_note
from test_m4_notion import api, hub, note_mod, published, regenerate_with_user_edits  # noqa: F401 (pytest fixture)
from test_p1_week import TITLE

from conftest import cli

NEW = "내가 고친 제목"


def rename(page: dict, text: str) -> None:
    page["properties"]["Title"]["title"] = [{"type": "text", "text": {"content": text}, "plain_text": text}]


def notion_title(page: dict) -> str:
    return "".join(t["plain_text"] for t in page["properties"]["Title"]["title"])


def test_sync_keeps_title_edited_in_notion(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    assert "제목 반영" not in cli("sync").output  # 고치지 않았으면 아무 일도 없다

    rename(page, NEW)
    out = cli("sync").output

    assert f"제목 반영: {TITLE} → {NEW}" in out
    assert only_note(home)["title"] == NEW
    assert "동기화할 것이 없습니다" in cli("sync").output  # 같은 제목을 다시 알리지 않는다
    assert NEW in cli("sessions").output and TITLE not in cli("sessions").output
    assert NEW in cli("week").output


def test_regenerated_note_keeps_edited_title(hub, home, tmp_path, monkeypatch, note_mod):
    """재생성 전에 Notion 상태를 가져오므로, 방금 고친 제목도 AI 제목으로 덮어쓰지 않는다."""
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    rename(page, NEW)

    page = regenerate_with_user_edits(hub, home, note_mod, monkeypatch, "--force")

    assert notion_title(page) == NEW
    assert "새 요약" in hub.text_of(hub.toggle(page["id"])["id"])  # 본문은 새로 만들어졌다
    assert only_note(home)["title"] == NEW
