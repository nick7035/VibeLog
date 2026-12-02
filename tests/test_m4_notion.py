"""M4 인수 테스트: Notion 게시·동기화 (PRD 9장, 12장 중 Notion 관련 항목).

테스트가 전제하는 구현 계약:
- `vibelog notion-setup <허브 URL|ID>`: 토큰을 keyring에 넣고 허브 아래 Projects, Dev Notes를 만든다.
  ID는 `%LOCALAPPDATA%\\VibeLog\\notion.json`에 둔다 (토큰은 넣지 않는다).
- `vibelog note`는 노트를 만든 뒤 Notion에 Draft로 올린다 (설정이 없으면 로컬 Markdown만).
- `vibelog sync`: 스풀 비우기 → Status 가져오기 → 밀린 노트 게시.
- HTTP는 `vibelog.notion._TRANSPORT`, 대기는 `vibelog.notion._sleep`, 토큰은 `notion.get_token`/`set_token`. 테스트는 이것을 바꿔 끼운다.

FakeNotion은 공식 문서의 제한(2026-03-11)을 그대로 검사한다: 버전 헤더, text.content 2000자, 배열 100개, 요청당 중첩 2단계.
실제 Notion API는 호출하지 않는다.
"""

from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict

import httpx
import pytest

from conftest import cli, db, spool_files
from test_m2_snapshot import T1_UPS, hook
from test_m3_note import note_json, only_note, repo_with_prd, t1_session, use_claude

HUB = "0123456789abcdef0123456789abcdef"
HUB_URL = f"https://www.notion.so/VibeLog-{HUB}?pvs=4"
TOKEN = "ntn_" + "t3st" * 12


# ---------- 가짜 Notion ----------

def _plain(rich_text: list[dict]) -> str:
    return "".join(t["text"]["content"] for t in rich_text)


class FakeNotion:
    page_size = 3  # 페이지네이션을 실제로 타게 작게 둔다

    def __init__(self):
        self.pages: dict[str, dict] = {HUB: {"id": HUB, "object": "page", "in_trash": False, "properties": {}}}
        self.databases: dict[str, dict] = {}
        self.sources: dict[str, dict] = {}
        self.blocks: dict[str, dict] = {}
        self.children: dict[str, list[str]] = defaultdict(list)
        self.requests: list[tuple[str, str, dict | None]] = []
        self.rules: list[list] = []  # [method, 경로 정규식, 응답 만드는 함수, 남은 횟수]

    def fail(self, method: str, pattern: str, make, times: int = 1) -> None:
        self.rules.append([method, pattern, make, times])

    # -- 관찰 --

    def note_pages(self) -> list[dict]:
        return [p for p in self.pages.values() if p.get("source") == self.source_named("Dev Notes")]

    def project_pages(self) -> list[dict]:
        return [p for p in self.pages.values() if p.get("source") == self.source_named("Projects")]

    def source_named(self, title: str) -> str | None:
        return next((s for s, v in self.sources.items() if v["title"] == title), None)

    def tree(self, parent: str) -> list[dict]:
        return [self.blocks[b] for b in self.children[parent]]

    def toggle(self, page_id: str) -> dict:
        found = [b for b in self.tree(page_id) if b["type"] == "toggle"]
        assert len(found) == 1
        return found[0]

    def text_of(self, block_id: str) -> str:
        out = []
        for b in self.tree(block_id):
            rich = b[b["type"]].get("rich_text", [])
            out.append(_plain(rich))
            out.append(self.text_of(b["id"]))
        return "\n".join(out)

    def set_status(self, page: dict, status: str) -> None:
        page["properties"]["Status"]["select"] = {"name": status}

    # -- 서버 --

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Notion-Version"] == "2026-03-11"
        assert request.headers["Authorization"].startswith("Bearer ")
        method, path = request.method, request.url.path.removeprefix("/v1")
        body = json.loads(request.content) if request.content else None
        self.requests.append((method, path, body))
        for rule in self.rules:
            if rule[3] > 0 and rule[0] == method and re.fullmatch(rule[1], path):
                rule[3] -= 1
                result = rule[2](request)
                if isinstance(result, httpx.Response):
                    return result
                if isinstance(result, tuple):  # (응답, "after"): 서버는 처리하고 응답만 잃어버린 경우
                    self._route(method, path, body, request)
                    raise result[0]
                raise result
        return self._route(method, path, body, request)

    def _route(self, method, path, body, request) -> httpx.Response:
        parts = path.strip("/").split("/")
        match method, parts:
            case "GET", ["pages", pid]:
                return self._page(pid)
            case "POST", ["pages"]:
                return self._create_page(body)
            case "PATCH", ["pages", pid]:
                return self._update_page(pid, body)
            case "POST", ["databases"]:
                return self._create_database(body)
            case "GET", ["databases", did]:
                return self._ok(self.databases[did])
            case "GET", ["data_sources", sid]:
                return self._ok({"object": "data_source", "id": sid}) if sid in self.sources else self._missing()
            case "POST", ["data_sources", sid, "query"]:
                return self._query(sid, body)
            case "GET", ["blocks", bid, "children"]:
                return self._list(bid, request)
            case "PATCH", ["blocks", bid, "children"]:
                return self._append(bid, body)
            case "DELETE", ["blocks", bid]:
                return self._delete(bid)
        raise AssertionError(f"문서에 없는 호출: {method} {path}")

    def _ok(self, data) -> httpx.Response:
        return httpx.Response(200, json=data)

    def _missing(self) -> httpx.Response:
        return httpx.Response(404, json={"object": "error", "code": "object_not_found", "message": "not found"})

    def _bad(self, message: str) -> httpx.Response:
        return httpx.Response(400, json={"object": "error", "code": "validation_error", "message": message})

    def _page(self, pid: str) -> httpx.Response:
        return self._ok(self.pages[pid]) if pid in self.pages else self._missing()

    def _store(self, parent: str, blocks: list[dict], depth: int = 1) -> None:
        assert len(blocks) <= 100, "children은 100개까지"
        assert not blocks or depth <= 2, "요청당 중첩은 2단계까지"
        for block in blocks:
            kind = block["type"]
            content = json.loads(json.dumps(block[kind]))
            nested = content.pop("children", [])
            rich = content.get("rich_text", [])
            for t in rich:
                t["plain_text"] = t["text"]["content"]
            assert len(rich) <= 100, "rich_text 배열은 100개까지"
            assert all(len(t["text"]["content"]) <= 2000 for t in rich), "text.content는 2000자까지"
            bid = uuid.uuid4().hex
            self.blocks[bid] = {"object": "block", "id": bid, "type": kind, kind: content, "in_trash": False,
                                "has_children": bool(nested)}
            self.children[parent].append(bid)
            self._store(bid, nested, depth + 1)

    def _create_page(self, body) -> httpx.Response:
        assert body["parent"]["type"] == "data_source_id", "2026-03-11: 페이지 부모는 data_source_id"
        source = body["parent"]["data_source_id"]
        schema = self.sources[source]["properties"]
        assert set(body["properties"]) <= set(schema), "없는 속성"
        pid = uuid.uuid4().hex
        self.pages[pid] = {"object": "page", "id": pid, "source": source, "in_trash": False,
                           "properties": {k: self._prop(v) for k, v in body["properties"].items()}}
        self._store(pid, body.get("children", []))
        return self._ok(self.pages[pid])

    def _prop(self, value: dict) -> dict:
        value = json.loads(json.dumps(value))
        for key in ("title", "rich_text"):
            for t in value.get(key, []):
                t["plain_text"] = t["text"]["content"]
        return value

    def _update_page(self, pid, body) -> httpx.Response:
        page = self.pages[pid]
        if page["in_trash"]:
            return self._bad("Can't edit page that is in trash")
        assert "archived" not in body, "2026-03-11: in_trash를 쓴다"
        if "in_trash" in body:
            page["in_trash"] = body["in_trash"]
            return self._ok(page)
        schema = self.sources[page["source"]]["properties"]
        assert set(body["properties"]) <= set(schema)
        page["properties"].update({k: self._prop(v) for k, v in body["properties"].items()})
        return self._ok(page)

    def _create_database(self, body) -> httpx.Response:
        assert body["parent"] == {"type": "page_id", "page_id": HUB}
        for prop in body["initial_data_source"]["properties"].values():
            assert prop["type"] in prop, "속성에는 type과 같은 이름의 키가 있어야 한다"
        did, sid = uuid.uuid4().hex, uuid.uuid4().hex
        title = _plain(body["title"])
        self.sources[sid] = {"title": title, "properties": body["initial_data_source"]["properties"]}
        self.databases[did] = {"object": "database", "id": did, "data_sources": [{"id": sid, "name": title}]}
        self.blocks[did] = {"object": "block", "id": did, "type": "child_database",
                            "child_database": {"title": title}, "has_children": False}
        self.children[HUB].append(did)
        return self._ok({"object": "database", "id": did})  # 문서: 부분 객체가 올 수 있다

    def _matches(self, page: dict, flt: dict | None) -> bool:
        if not flt:
            return True
        prop = page["properties"].get(flt["property"], {})
        kind = "title" if "title" in flt else "rich_text"
        return _plain(prop.get(kind, [])) == flt[kind]["equals"]

    def _paged(self, items: list, cursor: str | None) -> httpx.Response:
        start = int(cursor or 0)
        chunk = items[start:start + self.page_size]
        more = start + self.page_size < len(items)
        return self._ok({"object": "list", "results": chunk, "has_more": more,
                         "next_cursor": str(start + self.page_size) if more else None})

    def _query(self, sid, body) -> httpx.Response:
        assert "in_trash" not in body, "문서: in_trash는 쿼리 본문 파라미터가 아니다"
        found = [p for p in self.pages.values()
                 if p.get("source") == sid and not p["in_trash"] and self._matches(p, body.get("filter"))]
        return self._paged(found, body.get("start_cursor"))

    def _list(self, bid, request) -> httpx.Response:
        return self._paged(self.tree(bid), request.url.params.get("start_cursor"))

    def _append(self, bid, body) -> httpx.Response:
        assert "after" not in body, "2026-03-11: after 대신 position"
        self._store(bid, body["children"])
        return self._ok({"object": "list", "results": [], "has_more": False, "next_cursor": None})

    def _delete(self, bid) -> httpx.Response:
        if self.blocks[bid].get("in_trash"):  # 실제 Notion: 이미 지운 블록은 400
            return self._bad("Can't edit block that is archived. You must unarchive the block before editing.")
        for siblings in self.children.values():
            if bid in siblings:
                siblings.remove(bid)
        self.blocks[bid]["in_trash"] = True
        return self._ok(self.blocks[bid])


# ---------- 준비 ----------

@pytest.fixture
def api(home, monkeypatch):
    """가짜 Notion에 연결만 하고 setup은 하지 않은 상태."""
    from vibelog import notion

    fake = FakeNotion()
    fake.sleeps = []
    fake.saved_tokens = []
    monkeypatch.setattr(notion, "_TRANSPORT", httpx.MockTransport(fake))
    monkeypatch.setattr(notion, "_sleep", fake.sleeps.append)
    monkeypatch.setattr(notion, "get_token", lambda: TOKEN)
    monkeypatch.setattr(notion, "set_token", fake.saved_tokens.append)
    return fake


@pytest.fixture
def hub(api):
    cli("notion-setup", HUB_URL)
    return api


@pytest.fixture
def note_mod():
    from vibelog import note

    return note


def published(tmp_path, monkeypatch, note_mod, output=note_json):
    """세션 하나를 노트로 만들어 게시까지. 프로젝트 경로를 돌려준다."""
    proj = t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, output)
    cli("note")
    return proj


def session_id(home) -> str:
    return db(home).execute("SELECT external_session_id FROM sessions").fetchone()[0]


# ---------- 설정 ----------

def test_setup_creates_databases_with_prd_schema(api, home):
    cli("notion-setup", HUB_URL)

    notes = api.sources[api.source_named("Dev Notes")]["properties"]
    projects = api.sources[api.source_named("Projects")]["properties"]
    assert {k: v["type"] for k, v in projects.items()} == {"Name": "title", "Language": "multi_select", "Last Note": "date"}
    assert {k: v["type"] for k, v in notes.items()} == {
        "Title": "title", "Project": "relation", "Tool": "select", "Status": "select", "Verification": "select",
        "Created": "date", "VibeLog ID": "rich_text"}
    assert notes["Project"]["relation"]["data_source_id"] == api.source_named("Projects")
    assert [o["name"] for o in notes["Status"]["select"]["options"]] == ["Draft", "Published", "Archived"]
    assert [o["name"] for o in notes["Verification"]["select"]["options"]] == ["실행", "미실행", "실패"]


def test_setup_twice_reuses_databases(api, home):
    cli("notion-setup", HUB_URL)
    cli("notion-setup", HUB)
    assert len(api.databases) == 3  # Projects, Dev Notes, Troubleshooting (P1)


def test_setup_stores_token_in_keyring_only(api, home, monkeypatch):
    from vibelog import notion

    monkeypatch.setattr(notion, "get_token", lambda: None)
    cli("notion-setup", HUB_URL, input=TOKEN + "\n")

    assert api.saved_tokens == [TOKEN]
    assert TOKEN not in (home / "notion.json").read_text(encoding="utf-8")


def test_setup_with_bad_hub_id_fails(api):
    from typer.testing import CliRunner
    from vibelog.cli import app

    result = CliRunner().invoke(app, ["notion-setup", "not-a-page"])
    assert result.exit_code == 1 and api.databases == {}


# ---------- 게시 ----------

def test_note_is_published_as_draft_with_memo_above_ai_toggle(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)

    row = only_note(home)
    (page,) = hub.note_pages()
    (project,) = hub.project_pages()
    props = page["properties"]
    assert row["notion_page_id"] == page["id"] and row["sync_error"] is None and row["synced_hash"] == row["content_hash"]
    assert props["Status"]["select"]["name"] == "Draft"
    assert props["Tool"]["select"]["name"] == "Claude"
    assert props["Verification"]["select"]["name"] == "미실행"
    assert props["Project"]["relation"] == [{"id": project["id"]}]
    assert _plain(props["VibeLog ID"]["rich_text"]) == row["id"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", props["Created"]["date"]["start"])
    assert project["properties"]["Last Note"]["date"]["start"] == props["Created"]["date"]["start"]

    top = hub.tree(page["id"])
    assert [b["type"] for b in top] == ["heading_2", "paragraph", "toggle"]
    assert _plain(top[0]["heading_2"]["rich_text"]) == "내 메모"
    assert _plain(top[2]["toggle"]["rich_text"]) == "AI 노트 · VibeLog 자동 생성"
    headings = [_plain(b["heading_2"]["rich_text"]) for b in hub.tree(top[2]["id"]) if b["type"] == "heading_2"]
    assert headings == ["요약", "내가 한 질문", "작업 흐름", "변경 파일", "구조와 데이터 흐름", "핵심 코드", "결정과 이유",
                        "시도와 실패", "트러블슈팅", "검증", "남은 일", "프롬프트 점수", "근거 목록"]


def test_markdown_structure_becomes_notion_blocks(api):
    from vibelog import notion

    blocks = notion.to_blocks("\n".join([
        "### 제목", "#### `a.py` *(추론)*", "", "- **`a.py`** — 고침 `F1`", "  - 왜: 이유", "1. 첫째",
        "> 코드 근거 제한", "````", "### 코드 안의 줄", "- 목록 아님", "````", "본문"]))

    assert [b["type"] for b in blocks] == ["heading_2", "heading_3", "bulleted_list_item", "numbered_list_item", "quote",
                                           "code", "paragraph"]
    bullet = blocks[2]["bulleted_list_item"]
    assert [(t["text"]["content"], t.get("annotations")) for t in bullet["rich_text"]] == [
        ("a.py", {"bold": True, "code": True}), (" — 고침 ", None), ("F1", {"code": True})]
    assert _plain(bullet["children"][0]["bulleted_list_item"]["rich_text"]) == "왜: 이유"
    assert blocks[1]["heading_3"]["rich_text"][-1] == {
        "type": "text", "text": {"content": "(추론)"}, "annotations": {"italic": True}}
    assert _plain(blocks[5]["code"]["rich_text"]) == "### 코드 안의 줄\n- 목록 아님"


def test_long_note_respects_notion_limits(hub, home, tmp_path, monkeypatch, note_mod):
    """2000자 넘는 글과 100개 넘는 블록을 쪼개서 보낸다 (FakeNotion이 제한을 검사한다)."""
    def long_note(prompt):
        return note_json(prompt, summary={"text": "가" * 5000, "evidence_refs": []},
                         timeline=[{"text": f"단계 {i}", "evidence_refs": []} for i in range(250)],
                         key_code=[{"file": "a.py", "code": "x = 1\n" * 2000, "explanation": "길다", "evidence_refs": []}])

    published(tmp_path, monkeypatch, note_mod, long_note)

    (page,) = hub.note_pages()
    text = hub.text_of(hub.toggle(page["id"])["id"])
    assert "가" * 5000 in text and "단계 249" in text and text.count("x = 1") == 2000


def test_same_note_published_twice_keeps_one_page(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    cli("note", "--session", session_id(home))
    cli("sync")
    cli("sync")

    assert len(hub.note_pages()) == 1 and len(hub.project_pages()) == 1
    assert len(hub.tree(hub.note_pages()[0]["id"])) == 3


def test_sync_with_nothing_new_sends_no_page_writes(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    hub.requests.clear()

    cli("sync")

    assert {(m, p.split("/")[-1]) for m, p, _ in hub.requests} == {("POST", "query")}


def test_crash_right_after_create_does_not_duplicate(hub, home, tmp_path, monkeypatch, note_mod):
    """페이지를 만든 직후 ID를 저장하기 전에 죽어도, 다음 실행이 VibeLog ID로 찾아 이어 쓴다."""
    from vibelog import notion

    original = notion._remember_page

    def die(*args):
        raise SystemExit("죽음")

    monkeypatch.setattr(notion, "_remember_page", die)
    proj = t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)
    from typer.testing import CliRunner
    from vibelog.cli import app

    CliRunner().invoke(app, ["note"])
    assert only_note(home)["notion_page_id"] is None and len(hub.note_pages()) == 1

    monkeypatch.setattr(notion, "_remember_page", original)
    cli("sync")

    (page,) = hub.note_pages()
    row = only_note(home)
    assert row["notion_page_id"] == page["id"] and row["synced_hash"] == row["content_hash"]
    assert "PRD를 docs/로 옮기고" in hub.text_of(hub.toggle(page["id"])["id"])
    assert proj.exists()


def test_project_move_keeps_notion_pages(hub, home, tmp_path, monkeypatch, note_mod):
    proj = published(tmp_path, monkeypatch, note_mod)
    moved = proj.parent / "moved"
    proj.rename(moved)
    cli("add", str(moved), input="y\n")

    cli("note", "--session", session_id(home))

    assert len(hub.note_pages()) == 1 and len(hub.project_pages()) == 1


# ---------- 갱신 ----------

def regenerate_with_user_edits(hub, home, note_mod, monkeypatch, *args):
    (page,) = hub.note_pages()
    memo = hub.tree(page["id"])[1]
    memo["paragraph"]["rich_text"] = [{"type": "text", "text": {"content": "내가 쓴 메모"}}]
    hub.set_status(page, "Published")
    use_claude(monkeypatch, note_mod, lambda prompt: note_json(prompt, summary={"text": "새 요약", "evidence_refs": []}))
    cli("note", "--session", session_id(home), *args)
    return page


def test_update_replaces_toggle_only_and_keeps_memo_and_status(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)

    page = regenerate_with_user_edits(hub, home, note_mod, monkeypatch, "--force")

    assert _plain(hub.tree(page["id"])[1]["paragraph"]["rich_text"]) == "내가 쓴 메모"
    assert page["properties"]["Status"]["select"]["name"] == "Published"
    text = hub.text_of(hub.toggle(page["id"])["id"])
    assert "새 요약" in text and text.count("### ") == 0
    assert text.count("요약") == text.count("새 요약") + 1  # 제목 하나 + 새 내용: 옛 내용이 남지 않음
    assert only_note(home)["status"] == "published"


def test_update_never_sends_status(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    hub.requests.clear()

    regenerate_with_user_edits(hub, home, note_mod, monkeypatch, "--force")

    patches = [b for m, p, b in hub.requests if m == "PATCH" and p.startswith("/pages/")]
    assert patches and all("Status" not in b["properties"] for b in patches)


def test_published_note_is_not_regenerated_without_force(hub, home, tmp_path, monkeypatch, note_mod):
    """Notion에서 막 승인한 노트도 지켜야 하므로, 재생성 전에 Status를 먼저 가져온다."""
    published(tmp_path, monkeypatch, note_mod)
    before = only_note(home)

    page = regenerate_with_user_edits(hub, home, note_mod, monkeypatch)

    assert only_note(home)["content_hash"] == before["content_hash"]
    assert "새 요약" not in hub.text_of(hub.toggle(page["id"])["id"])


def test_interrupted_update_is_finished_by_next_sync(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    hub.fail("PATCH", r"/blocks/[0-9a-f]+/children", lambda r: httpx.Response(400, json={"code": "x", "message": "거부"}))

    use_claude(monkeypatch, note_mod, lambda prompt: note_json(prompt, summary={"text": "새 요약", "evidence_refs": []}))
    cli("note", "--session", session_id(home))

    row = only_note(home)
    assert row["sync_error"] and row["sync_attempts"] == 1
    cli("sync")

    (page,) = hub.note_pages()
    row = only_note(home)
    assert row["sync_error"] is None and row["sync_attempts"] == 0
    assert "새 요약" in hub.text_of(hub.toggle(page["id"])["id"])


def test_update_survives_lost_delete_response(hub, home, tmp_path, monkeypatch, note_mod):
    """실사용(2026-12-02): 블록 삭제의 응답이 끊겨 다시 보내면 Notion은 "이미 지운 블록"이라고 400을 준다.
    지우려던 블록이 지워진 것이니 성공으로 보고 갱신을 마친다."""
    published(tmp_path, monkeypatch, note_mod)
    hub.fail("DELETE", r"/blocks/[0-9a-f]+", lambda r: (httpx.ReadTimeout("응답 없음"), "after"))

    use_claude(monkeypatch, note_mod, lambda prompt: note_json(prompt, summary={"text": "새 요약", "evidence_refs": []}))
    cli("note", "--session", session_id(home))

    (page,) = hub.note_pages()
    assert only_note(home)["sync_error"] is None
    assert "새 요약" in hub.text_of(hub.toggle(page["id"])["id"])


def test_deleted_toggle_is_recreated_without_touching_memo(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    hub.children[page["id"]].remove(hub.toggle(page["id"])["id"])

    use_claude(monkeypatch, note_mod, lambda prompt: note_json(prompt, summary={"text": "새 요약", "evidence_refs": []}))
    cli("note", "--session", session_id(home))

    assert [b["type"] for b in hub.tree(page["id"])] == ["heading_2", "paragraph", "toggle"]


def test_trashed_page_is_left_alone(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    page["in_trash"] = True

    use_claude(monkeypatch, note_mod, lambda prompt: note_json(prompt, summary={"text": "새 요약", "evidence_refs": []}))
    out = cli("note", "--session", session_id(home)).output
    cli("sync")

    assert "휴지통" in out and len(hub.pages) == 3  # 허브 + 프로젝트 + 노트: 새 페이지를 만들지 않음
    assert only_note(home)["sync_error"] is None


# ---------- 상태 가져오기 ----------

def test_sync_pulls_approval_status_into_db(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()

    hub.set_status(page, "Published")
    assert "Published" in cli("sync").output
    assert only_note(home)["status"] == "published"

    hub.set_status(page, "Draft")
    cli("sync")
    assert only_note(home)["status"] == "draft"


def test_archived_keeps_local_status(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    (page,) = hub.note_pages()
    hub.set_status(page, "Archived")

    cli("sync")

    assert only_note(home)["status"] == "draft"


def test_sync_drains_spool_first(hub, home, tmp_path):
    proj = repo_with_prd(tmp_path)
    cli("add", str(proj))
    hook(T1_UPS, proj)
    assert spool_files(home)

    cli("sync")

    assert not spool_files(home)


# ---------- 오류 ----------

def too_many(request):
    return httpx.Response(429, headers={"Retry-After": "7"}, json={"code": "rate_limited", "message": "느리게"})


def server_error(request):
    return httpx.Response(503, json={"code": "service_unavailable", "message": "점검"})


def test_429_waits_retry_after_then_succeeds(hub, home, tmp_path, monkeypatch, note_mod):
    hub.fail("POST", "/pages", too_many, times=2)

    published(tmp_path, monkeypatch, note_mod)

    assert hub.sleeps.count(7) == 2
    assert len(hub.note_pages()) == 1 and only_note(home)["sync_error"] is None


def test_5xx_on_reads_backs_off_exponentially(hub, home, tmp_path, monkeypatch, note_mod):
    from vibelog import notion

    client = notion.Client(TOKEN)
    hub.fail("GET", "/pages/" + HUB, server_error, times=3)
    hub.sleeps.clear()

    assert client.request("GET", "/pages/" + HUB)["id"] == HUB
    waits = [s for s in hub.sleeps if s >= 0.5]
    assert waits == sorted(waits) and len(waits) == 3 and waits[0] * 4 == waits[2]


def test_retries_stop_after_five(hub):
    from vibelog import notion

    client = notion.Client(TOKEN)
    hub.fail("GET", "/pages/" + HUB, server_error, times=99)
    hub.requests.clear()

    with pytest.raises(notion.NotionError):
        client.request("GET", "/pages/" + HUB)
    assert len(hub.requests) == 6  # 처음 1회 + 재시도 5회


def test_lost_create_response_does_not_duplicate(hub, home, tmp_path, monkeypatch, note_mod):
    """쓰기는 503·응답 유실이어도 저장됐을 수 있다. 그 자리에서 다시 보내지 않고 다음 실행이 조회부터 한다."""
    hub.fail("POST", "/pages", lambda r: (httpx.ReadTimeout("응답 없음"), "after"))
    # 프로젝트 페이지 생성에서 응답을 잃어버린다
    published(tmp_path, monkeypatch, note_mod)
    assert only_note(home)["sync_error"]
    assert len(hub.project_pages()) == 1 and not hub.note_pages()

    hub.fail("POST", "/pages", lambda r: (httpx.ReadTimeout("응답 없음"), "after"))
    cli("sync")  # 프로젝트는 이름으로 찾아 재사용, 노트 페이지 생성에서 또 응답을 잃어버린다
    assert only_note(home)["sync_error"]
    assert len(hub.note_pages()) == 1

    cli("sync")
    row = only_note(home)
    assert len(hub.project_pages()) == 1 and len(hub.note_pages()) == 1
    assert row["notion_page_id"] == hub.note_pages()[0]["id"] and row["sync_error"] is None


def test_offline_sync_records_error_and_finishes_after_reconnect(hub, home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)
    hub.fail("POST", ".*", lambda r: httpx.ConnectError("인터넷 끊김"), times=99)
    hub.fail("GET", ".*", lambda r: httpx.ConnectError("인터넷 끊김"), times=99)

    out = cli("note").output

    assert "[!!]" in out
    row = only_note(home)
    assert row["status"] == "draft" and row["sync_error"] and row["sync_attempts"] == 1
    assert not hub.note_pages()

    hub.rules.clear()
    cli("sync")

    assert len(hub.note_pages()) == 1 and only_note(home)["sync_error"] is None


def test_requests_stay_under_three_per_second(hub):
    from vibelog import notion

    client = notion.Client(TOKEN)
    hub.sleeps.clear()
    for _ in range(4):
        client.request("GET", "/pages/" + HUB)

    assert len(hub.sleeps) == 3 and all(0.3 < s <= 0.34 for s in hub.sleeps)


# ---------- 보안·범위 ----------

def test_notion_page_has_no_secrets(hub, home, tmp_path, monkeypatch, note_mod):
    """AI 출력에 토큰이 섞여도 Notion에는 가려서 보낸다."""
    leaked = "ntn_" + "s3cr" * 12
    published(tmp_path, monkeypatch, note_mod, lambda prompt: note_json(
        prompt, title=f"토큰 {leaked}", summary={"text": f"password=hunter2 {leaked}", "evidence_refs": []}))

    sent = json.dumps([b for _, _, b in hub.requests], ensure_ascii=False)
    assert leaked not in sent and "hunter2" not in sent
    assert "[REDACTED]" in sent


def test_token_is_not_written_to_db_or_logs(hub, home, tmp_path, monkeypatch, note_mod):
    published(tmp_path, monkeypatch, note_mod)
    for path in home.rglob("*"):
        if path.is_file():
            assert TOKEN.encode() not in path.read_bytes(), path


def test_note_without_setup_stays_local(home, tmp_path, monkeypatch, note_mod):
    t1_session(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)

    out = cli("note").output

    assert "notion-setup" in out
    assert only_note(home)["status"] == "draft"


def test_sync_without_setup_explains(home):
    from typer.testing import CliRunner
    from vibelog.cli import app

    result = CliRunner().invoke(app, ["sync"])
    assert result.exit_code == 1 and "notion-setup" in result.output


def test_worker_never_touches_notion():
    from vibelog import ingest

    source = open(ingest.__file__, encoding="utf-8").read()
    assert "notion" not in source and "httpx" not in source


def test_doctor_reports_notion_connection(hub, home, tmp_path, monkeypatch, note_mod):
    assert "[OK] Notion 연결" in cli("doctor").output

    hub.fail("GET", "/data_sources/.*", lambda r: httpx.Response(401, json={"code": "unauthorized", "message": "토큰 오류"}))
    assert "[!!] Notion" in cli("doctor").output


def test_doctor_reports_unsynced_notes(hub, home, tmp_path, monkeypatch, note_mod):
    hub.fail("POST", "/pages", lambda r: httpx.Response(400, json={"code": "x", "message": "거부됨"}))
    published(tmp_path, monkeypatch, note_mod)

    out = cli("doctor").output

    assert "[!!] Notion 게시 대기 1건" in out and "거부됨" in out


def test_multiline_evidence_stays_one_list_item(api, note_mod):
    """근거 설명에 여러 줄 명령이 들어 있어도 목록 항목 하나로 남는다."""
    from vibelog import notion
    from vibelog.schema import Note

    statement = {"text": "x", "evidence_refs": []}
    note = Note(title="t", goal=statement, summary=statement, timeline=[], changes=[], architecture=statement, key_code=[],
                decisions=[], mistakes=[], verification={"status": "미실행", "detail": "없음"}, next_steps=[])
    material = note_mod.Material(context="", refs={"E1": note_mod.Ref("event", "1", "명령: ls\n…[3자 생략]…\necho")},
                                 questions=[], tests=[], scope_text="s", limited=False)

    blocks = notion.ai_blocks(note_mod.render(note, material, "id", "p"))

    assert blocks[-1]["type"] == "bulleted_list_item"
    assert blocks[-2]["type"] == "heading_2"
