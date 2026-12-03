"""Notion 게시와 상태 가져오기 (PRD 9장). API 버전 2026-03-11.

- `vibelog notion-setup`: 허브 페이지 아래 Projects, Dev Notes를 만들고(있으면 재사용) ID를 notion.json에 둔다. 토큰은 keyring에만.
- 게시(push): content_hash가 synced_hash와 다른 노트를 올린다. 새 페이지는 Draft로 만들고 ID를 바로 저장한다.
  만들기 전에 VibeLog ID로 조회해 고아 페이지가 있으면 그것을 쓴다.
- 갱신: 토글 안만 지우고 다시 쓴다. "내 메모"는 건드리지 않고, Status는 보내지 않는다.
  토글을 다시 쓰다 끊겨도 synced_hash가 그대로라 다음 실행이 처음부터 다시 쓴다.
- 가져오기(pull): Dev Notes의 Status를 notes.status에 반영한다. Archived이거나 페이지가 휴지통에 있으면
  notes.archived로 표시한다 (status는 그대로). 되돌리면 푼다.
- Troubleshooting(P1): 노트를 올린 뒤 그 노트의 항목을 Dev Note·Project 관계로 올린다. 생성·고아 조회·토글 교체는 노트와 같고,
  항목은 노트에서 파생된 값이라 Status(해결/미해결)도 갱신 때 보낸다. removed 항목은 페이지를 휴지통으로 보내고 행을 지운다.
  v1.5 전에 notion-setup을 했다면(설정에 DB가 없으면) 처음 올릴 때 허브 아래에 Troubleshooting DB를 만든다.

재시도: 429·529는 Retry-After만큼 기다린다. 5xx·네트워크 오류는 읽기와 같은 요청을 반복해도 되는 쓰기만 지수 백오프로 재시도한다.
페이지 생성과 블록 추가는 실패 응답을 받아도 저장됐을 수 있어 그 자리에서 다시 보내지 않고, 다음 실행의 조회·재작성에 맡긴다.

워커는 이 모듈을 쓰지 않는다. 외부 전송은 `vibelog note`, `vibelog sync`, `vibelog notion-setup`, `vibelog doctor`(연결 확인)뿐이다.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx
import keyring

from vibelog import db
from vibelog import hook as redact
from vibelog import note as note_mod
from vibelog.schema import ISSUE_STATUS

API = "https://api.notion.com/v1/"
VERSION = "2026-03-11"
KEYRING_SERVICE, KEYRING_USER = "vibelog", "notion"
TOOL = "Claude"            # body_json에 tool이 없는 노트(P1 이전)의 Tool 속성
TIMEOUT_S = 30
MAX_RETRIES = 5
FIRST_BACKOFF_S = 0.5
MIN_INTERVAL_S = 0.34      # 초당 평균 3회 이하
MAX_TEXT = 1000            # text.content는 2000자까지. 이모지가 UTF-16 2자로 세어져도 넘지 않는 값
MAX_ITEMS = 100            # children, rich_text 배열 길이

STATUS_FROM_NOTION = {"Draft": "draft", "Published": "published"}
LIST_TYPES = ("bulleted_list_item", "numbered_list_item")

_TRANSPORT: httpx.BaseTransport | None = None  # 테스트가 바꿔 끼운다
_sleep = time.sleep

_PAGE_ID = re.compile(r"([0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12})(?:[/?#]|$)", re.I)
_FENCE = re.compile(r"(`{3,})\w*")
_HEADING = re.compile(r"(#{3,4}) (.*)")
_BULLET = re.compile(r"(\s*)- (.*)")
_NUMBERED = re.compile(r"\d+\. (.*)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_INLINE = re.compile(r"(`[^`]+`|\*\(추론\)\*)")


class NotionError(RuntimeError):
    """fatal이면 다음 노트를 시도해도 소용없다 (인터넷 끊김, 토큰 오류, 재시도 소진)."""

    def __init__(self, message: str, fatal: bool = False, status: int | None = None):
        super().__init__(message)
        self.fatal = fatal
        self.status = status


# ---------- 설정 ----------

def get_token() -> str | None:
    return keyring.get_password(KEYRING_SERVICE, KEYRING_USER)


def set_token(token: str) -> None:
    keyring.set_password(KEYRING_SERVICE, KEYRING_USER, token)


def config_path() -> Path:
    return db.home() / "notion.json"


def configured() -> bool:
    return config_path().is_file()


def load_config() -> dict:
    return json.loads(config_path().read_text(encoding="utf-8"))


def save_config(config: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def parse_page_id(text: str) -> str:
    """Notion 페이지 URL이나 ID에서 페이지 ID를 뽑는다."""
    m = _PAGE_ID.search(text.strip())
    if not m:
        raise ValueError(f"Notion 페이지 URL이나 ID가 아닙니다: {text}")
    return m.group(1).replace("-", "").lower()


# ---------- HTTP ----------

def _error_text(response: httpx.Response) -> str:
    try:
        data = response.json()
        return f"{response.status_code} {data.get('code')}: {data.get('message')}"
    except ValueError:
        return f"{response.status_code}: {response.text[:200]}"


class Client:
    def __init__(self, token: str, retries: int = MAX_RETRIES):
        self.retries = retries
        self.http = httpx.Client(
            base_url=API, timeout=TIMEOUT_S, transport=_TRANSPORT,
            headers={"Authorization": f"Bearer {token}", "Notion-Version": VERSION})
        self._last = 0.0

    def _throttle(self) -> None:
        wait = self._last + MIN_INTERVAL_S - time.monotonic()
        if wait > 0:
            _sleep(wait)
        self._last = time.monotonic()

    def request(self, method: str, path: str, body: dict | None = None, *, repeatable: bool | None = None) -> dict:
        """repeatable: 저장됐을지 모르는 요청을 다시 보내도 결과가 같은가. 기본은 GET·DELETE만."""
        if repeatable is None:
            repeatable = method in ("GET", "DELETE")
        backoff = FIRST_BACKOFF_S
        for attempt in range(self.retries + 1):
            self._throttle()
            wait = backoff
            try:
                response = self.http.request(method, path.lstrip("/"), json=body)
            except httpx.TransportError as e:
                never_arrived = isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout))
                if not (repeatable or never_arrived):
                    raise NotionError(f"응답을 받지 못했습니다: {e}") from e
                error = f"네트워크 오류: {e}"
            else:
                if response.is_success:
                    return response.json()
                error = _error_text(response)
                status = response.status_code
                if status in (429, 529) and "public_api_request_blocked" not in error:
                    wait = int(response.headers.get("Retry-After") or backoff)
                elif not (status >= 500 and repeatable):
                    raise NotionError(error, fatal=status == 401, status=status)
            if attempt < self.retries:
                _sleep(wait)
                backoff *= 2
        raise NotionError(error, fatal=True)

    def query(self, data_source_id: str, filter: dict | None = None) -> Iterator[dict]:
        body: dict = {"page_size": 100}
        if filter:
            body["filter"] = filter
        while True:
            data = self.request("POST", f"/data_sources/{data_source_id}/query", body, repeatable=True)
            yield from data["results"]
            if not data["has_more"]:
                return
            body["start_cursor"] = data["next_cursor"]

    def children(self, block_id: str) -> Iterator[dict]:
        cursor = ""
        while True:
            data = self.request("GET", f"/blocks/{block_id}/children?page_size=100{cursor}")
            yield from data["results"]
            if not data["has_more"]:
                return
            cursor = f"&start_cursor={data['next_cursor']}"

    def append(self, block_id: str, blocks: list[dict]) -> None:
        for start in range(0, len(blocks), MAX_ITEMS):
            self.request("PATCH", f"/blocks/{block_id}/children", {"children": blocks[start:start + MAX_ITEMS]})


def client(retries: int = MAX_RETRIES) -> Client:
    token = get_token()
    if not token:
        raise NotionError("Notion 토큰이 없습니다. `vibelog notion-setup <허브 페이지 URL>`을 실행하세요.", fatal=True)
    return Client(token, retries)


# ---------- 허브 ----------

def _title(text: str) -> list[dict]:
    return [_text(text[:MAX_TEXT])]


def _options(*names: str) -> dict:
    return {"options": [{"name": n} for n in names]}


def _projects_schema() -> dict:
    return {
        "Name": {"type": "title", "title": {}},
        "Language": {"type": "multi_select", "multi_select": _options()},
        "Last Note": {"type": "date", "date": {}},
    }


def _notes_schema(projects_source: str) -> dict:
    return {
        "Title": {"type": "title", "title": {}},
        "Project": {"type": "relation", "relation": {"data_source_id": projects_source, "single_property": {}}},
        "Tool": {"type": "select", "select": _options("Claude", "Codex", "Antigravity")},
        "Status": {"type": "select", "select": _options("Draft", "Published", "Archived")},
        "Verification": {"type": "select", "select": _options("실행", "미실행", "실패")},
        "Created": {"type": "date", "date": {}},
        "VibeLog ID": {"type": "rich_text", "rich_text": {}},
    }


def _troubleshooting_schema(projects_source: str, notes_source: str) -> dict:
    return {
        "Title": {"type": "title", "title": {}},
        "Project": {"type": "relation", "relation": {"data_source_id": projects_source, "single_property": {}}},
        "Dev Note": {"type": "relation", "relation": {"data_source_id": notes_source, "single_property": {}}},
        "Status": {"type": "select", "select": _options(*ISSUE_STATUS)},
        "Created": {"type": "date", "date": {}},
        "VibeLog ID": {"type": "rich_text", "rich_text": {}},
    }


def _data_source(api: Client, database_id: str) -> str:
    return api.request("GET", f"/databases/{database_id}")["data_sources"][0]["id"]


def _database(api: Client, hub_id: str, existing: dict[str, str], title: str, properties) -> str:
    """허브 아래 title DB의 data source ID. 같은 이름의 DB가 이미 있으면 그대로 쓴다."""
    if title in existing:
        return _data_source(api, existing[title])
    created = api.request("POST", "/databases", {
        "parent": {"type": "page_id", "page_id": hub_id}, "title": _title(title),
        "initial_data_source": {"properties": properties()}})
    return _data_source(api, created["id"])


def _hub_databases(api: Client, hub_id: str) -> dict[str, str]:
    return {b["child_database"]["title"]: b["id"] for b in api.children(hub_id) if b["type"] == "child_database"}


def setup(hub: str, token: str) -> dict:
    """허브 아래 세 DB를 준비하고 설정을 저장한다. 같은 이름의 DB가 이미 있으면 그대로 쓴다."""
    hub_id = parse_page_id(hub)
    api = Client(token)
    api.request("GET", f"/pages/{hub_id}")
    existing = _hub_databases(api, hub_id)
    projects = _database(api, hub_id, existing, "Projects", _projects_schema)
    notes = _database(api, hub_id, existing, "Dev Notes", lambda: _notes_schema(projects))
    troubleshooting = _database(api, hub_id, existing, "Troubleshooting",
                                lambda: _troubleshooting_schema(projects, notes))
    config = {"hub_page_id": hub_id, "projects_data_source_id": projects, "notes_data_source_id": notes,
              "troubleshooting_data_source_id": troubleshooting}
    save_config(config)
    return config


def ensure_troubleshooting(api: Client, config: dict) -> str:
    """v1.5 전에 설정한 허브에는 Troubleshooting DB가 없다. 없으면 만들고 설정에 더한다."""
    if config.get("troubleshooting_data_source_id"):
        return config["troubleshooting_data_source_id"]
    hub_id = config["hub_page_id"]
    config["troubleshooting_data_source_id"] = _database(
        api, hub_id, _hub_databases(api, hub_id), "Troubleshooting",
        lambda: _troubleshooting_schema(config["projects_data_source_id"], config["notes_data_source_id"]))
    save_config(config)
    return config["troubleshooting_data_source_id"]


# ---------- Markdown → 블록 ----------

def _text(content: str, **annotations: bool) -> dict:
    item: dict = {"type": "text", "text": {"content": content}}
    if annotations:
        item["annotations"] = annotations
    return item


def _plain(rich: list[dict]) -> str:
    return "".join(t["plain_text"] for t in rich)


def _spans(text: str, **style: bool) -> list[dict]:
    return [_text(text[i:i + MAX_TEXT], **style) for i in range(0, len(text), MAX_TEXT)]


def rich_text(line: str) -> list[dict]:
    """note.render가 쓰는 인라인 표기(**굵게**, `코드`, *(추론)*)만 해석한다."""
    out: list[dict] = []
    for i, part in enumerate(_BOLD.split(line)):
        bold = {"bold": True} if i % 2 else {}
        for j, piece in enumerate(_INLINE.split(part)):
            if not piece:
                continue
            if not j % 2:
                out += _spans(piece, **bold)
            elif piece.startswith("`"):
                out += _spans(piece[1:-1], **bold, code=True)
            else:
                out += _spans("(추론)", **bold, italic=True)
    return out if len(out) <= MAX_ITEMS else _spans(line)[:MAX_ITEMS]


def _block(kind: str, text: str) -> dict:
    return {"type": kind, kind: {"rich_text": rich_text(text)}}


def _code(lines: list[str]) -> dict:
    return {"type": "code", "code": {"language": "plain text", "rich_text": _spans("\n".join(lines))[:MAX_ITEMS]}}


def to_blocks(markdown: str) -> list[dict]:
    """note.render 출력의 AI 영역을 Notion 블록으로 바꾼다. 중첩은 한 단계뿐이다 (요청당 2단계 제한 안)."""
    blocks: list[dict] = []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip():
            continue
        if fence := _FENCE.fullmatch(line):
            code = []
            while i < len(lines) and lines[i] != fence[1]:
                code.append(lines[i])
                i += 1
            i += 1
            blocks.append(_code(code))
        elif heading := _HEADING.fullmatch(line):
            blocks.append(_block("heading_2" if len(heading[1]) == 3 else "heading_3", heading[2]))
        elif bullet := _BULLET.fullmatch(line):
            item = _block("bulleted_list_item", bullet[2])
            if bullet[1] and blocks and blocks[-1]["type"] in LIST_TYPES:
                parent = blocks[-1]
                parent[parent["type"]].setdefault("children", []).append(item)
            else:
                blocks.append(item)
        elif numbered := _NUMBERED.fullmatch(line):
            blocks.append(_block("numbered_list_item", numbered[1]))
        elif line.startswith("> "):
            blocks.append(_block("quote", line[2:]))
        else:
            blocks.append(_block("paragraph", line.strip()))
    return blocks


def ai_blocks(markdown: str) -> list[dict]:
    """노트 Markdown에서 토글 안에 넣을 부분만 블록으로. 머리말 중 "코드 근거 제한"은 본문 맨 앞에 남긴다."""
    head, _, ai = markdown.partition(f"## {note_mod.AI_TITLE}\n")
    limited = [line for line in head.splitlines() if line.startswith("> 코드 근거 제한")]
    return to_blocks("\n".join(limited + [ai]))


# ---------- 게시 ----------

@dataclass
class SyncReport:
    published: list[str] = field(default_factory=list)   # 게시·갱신한 노트 제목
    trashed: list[str] = field(default_factory=list)     # Notion 휴지통에 있어 건너뛴 노트
    pulled: list[str] = field(default_factory=list)      # 상태가 바뀐 노트 ("제목: Published")
    renamed: list[str] = field(default_factory=list)     # Notion에서 고친 제목 ("옛 제목 → 새 제목")
    failed: list[tuple[str, str]] = field(default_factory=list)


def _local_day(ts: str) -> str:
    return datetime.fromisoformat(ts).astimezone().date().isoformat()


def _stored_title(row: sqlite3.Row) -> str:
    return note_mod.note_title(row)


def _sent_title(row: sqlite3.Row) -> str:
    """Title 속성에 보내는 값. Notion에서 고친 제목이 있으면 그것을 보낸다 (재생성해도 덮어쓰지 않는다)."""
    return redact.mask_text(_stored_title(row))


def _note_properties(row: sqlite3.Row, project_page: str) -> dict:
    """Status는 여기 넣지 않는다: 만들 때만 따로 붙이고, 갱신에서는 절대 보내지 않는다."""
    body = json.loads(row["body_json"])
    return {
        "Title": {"title": _title(_sent_title(row))},
        "Project": {"relation": [{"id": project_page}]},
        "Tool": {"select": {"name": body.get("tool", TOOL)}},
        "Verification": {"select": {"name": body["note"]["verification"]["status"]}},
        "Created": {"date": {"start": _local_day(row["created_at"])}},
        "VibeLog ID": {"rich_text": [_text(row["id"])]},
    }


def _project_page(conn: sqlite3.Connection, api: Client, config: dict, project: sqlite3.Row) -> str:
    if project["notion_page_id"]:
        return project["notion_page_id"]
    source = config["projects_data_source_id"]
    found = next(api.query(source, {"property": "Name", "title": {"equals": project["name"]}}), None)
    page = found or api.request("POST", "/pages", {
        "parent": {"type": "data_source_id", "data_source_id": source},
        "properties": {"Name": {"title": _title(project["name"])}}})
    with conn:
        conn.execute("UPDATE projects SET notion_page_id = ? WHERE id = ?", (page["id"], project["id"]))
    return page["id"]


def _remember_page(conn: sqlite3.Connection, note_id: str, page_id: str) -> None:
    with conn:
        conn.execute("UPDATE notes SET notion_page_id = ? WHERE id = ?", (page_id, note_id))


def _toggle_block() -> dict:
    return {"type": "toggle", "toggle": {"rich_text": [_text(note_mod.AI_TITLE)]}}


def _create_page(api: Client, source: str, properties: dict) -> dict:
    """"내 메모" 제목 + 빈 문단 + 빈 AI 토글로 페이지를 만든다."""
    memo = [{"type": "heading_2", "heading_2": {"rich_text": [_text("내 메모")]}},
            {"type": "paragraph", "paragraph": {"rich_text": []}}, _toggle_block()]
    return api.request("POST", "/pages", {
        "parent": {"type": "data_source_id", "data_source_id": source}, "properties": properties, "children": memo})


def _new_page(api: Client, config: dict, properties: dict) -> dict:
    return _create_page(api, config["notes_data_source_id"], {**properties, "Status": {"select": {"name": "Draft"}}})


def _find_toggle(api: Client, page_id: str) -> str | None:
    for block in api.children(page_id):
        if block["type"] == "toggle" and _plain(block["toggle"]["rich_text"]) == note_mod.AI_TITLE:
            return block["id"]
    return None


def _replace_toggle(api: Client, page_id: str, blocks: list[dict]) -> None:
    toggle = _find_toggle(api, page_id)
    if toggle is None:  # 내가 토글을 지웠다면 메모는 두고 맨 아래에 다시 만든다
        api.append(page_id, [_toggle_block()])
        toggle = _find_toggle(api, page_id)
    for block in list(api.children(toggle)):
        _delete_block(api, block["id"])
    api.append(toggle, blocks)


def _delete_block(api: Client, block_id: str) -> None:
    """응답이 끊겨 다시 보낸 삭제는 Notion이 "이미 지운 블록"이라며 400을 준다. 지워진 것이니 성공으로 본다."""
    try:
        api.request("DELETE", f"/blocks/{block_id}")
    except NotionError as e:
        if not (e.status == 400 and "is archived" in str(e)):
            raise


def _touch_project(conn: sqlite3.Connection, api: Client, project_id: str, project_page: str) -> None:
    last = conn.execute("SELECT MAX(created_at) FROM notes WHERE project_id = ? AND notion_page_id IS NOT NULL",
                        (project_id,)).fetchone()[0]
    api.request("PATCH", f"/pages/{project_page}",
                {"properties": {"Last Note": {"date": {"start": _local_day(last)}}}}, repeatable=True)


def _mark_synced(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    with conn:
        conn.execute("UPDATE notes SET synced_hash = ?, sync_error = NULL, sync_attempts = 0 WHERE id = ?",
                     (row["content_hash"], row["id"]))


def publish(conn: sqlite3.Connection, api: Client, config: dict, row: sqlite3.Row) -> bool:
    """노트 하나를 올린다. Notion 휴지통에 있어 건너뛰면 False."""
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (row["project_id"],)).fetchone()
    project_page = _project_page(conn, api, config, project)
    properties = _note_properties(row, project_page)

    page_id = row["notion_page_id"]
    if page_id and api.request("GET", f"/pages/{page_id}")["in_trash"]:
        _mark_synced(conn, row)  # 내가 지운 페이지다. 되살리지도, 새로 만들지도 않는다
        with conn:
            conn.execute("UPDATE notes SET archived = 1 WHERE id = ?", (row["id"],))
        return False
    if not page_id:
        orphan = next(api.query(config["notes_data_source_id"],
                                {"property": "VibeLog ID", "rich_text": {"equals": row["id"]}}), None)
        page_id = (orphan or _new_page(api, config, properties))["id"]
        _remember_page(conn, row["id"], page_id)
        if not orphan:
            properties = None  # 방금 같은 값으로 만들었다
    if properties:
        api.request("PATCH", f"/pages/{page_id}", {"properties": properties}, repeatable=True)

    _replace_toggle(api, page_id, ai_blocks(note_mod.render_stored(row, project["name"])))
    _touch_project(conn, api, project["id"], project_page)
    _mark_synced(conn, row)
    return True


def _page_gone(api: Client, page_id: str) -> bool:
    """페이지가 휴지통에 있거나 없어졌는지."""
    try:
        return bool(api.request("GET", f"/pages/{page_id}")["in_trash"])
    except NotionError as e:
        if e.status == 404:
            return True
        raise


def trash_page(api: Client, page_id: str) -> None:
    """페이지를 휴지통으로 보낸다. 이미 휴지통에 있거나 없어진 페이지면 할 일이 없다."""
    if not _page_gone(api, page_id):
        api.request("PATCH", f"/pages/{page_id}", {"in_trash": True}, repeatable=True)


def _pending(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM notes WHERE status != 'pending' AND body_json IS NOT NULL"
        " AND (synced_hash IS NULL OR synced_hash != content_hash) ORDER BY created_at").fetchall()


def push(conn: sqlite3.Connection, api: Client, config: dict, report: SyncReport) -> None:
    for row in _pending(conn):
        title = _stored_title(row)
        try:
            if publish(conn, api, config, row):
                report.published.append(title)
            else:
                report.trashed.append(title)
                _skip_entries(conn, row["id"])  # 노트 페이지가 휴지통이면 그 항목도 올리지 않는다
        except NotionError as e:
            with conn:
                conn.execute("UPDATE notes SET sync_error = ?, sync_attempts = sync_attempts + 1 WHERE id = ?",
                             (str(e), row["id"]))
            report.failed.append((title, str(e)))
            if e.fatal:
                return
    push_entries(conn, api, config, report)


# ---------- Troubleshooting (P1) ----------

def _skip_entries(conn: sqlite3.Connection, note_id: str) -> None:
    with conn:
        conn.execute("UPDATE troubleshooting SET synced_hash = content_hash, sync_error = NULL, sync_attempts = 0"
                     " WHERE note_id = ? AND removed = 0", (note_id,))


def _pending_entries(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """노트 페이지가 있는 항목 중 올릴 것(내용이 바뀜)과 휴지통으로 보낼 것(removed)."""
    return conn.execute(
        "SELECT t.*, n.notion_page_id AS note_page FROM troubleshooting t JOIN notes n ON n.id = t.note_id"
        " WHERE n.notion_page_id IS NOT NULL AND (t.removed = 1 OR t.synced_hash IS NULL OR t.synced_hash != t.content_hash)"
        " ORDER BY n.created_at, t.position").fetchall()


def _entry_title(row: sqlite3.Row) -> str:
    return "트러블슈팅: " + json.loads(row["body_json"])["issue"]["title"]


def _remember_entry_page(conn: sqlite3.Connection, entry_id: str, page_id: str) -> None:
    with conn:
        conn.execute("UPDATE troubleshooting SET notion_page_id = ? WHERE id = ?", (page_id, entry_id))


def _mark_entry_synced(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    with conn:
        conn.execute("UPDATE troubleshooting SET synced_hash = ?, sync_error = NULL, sync_attempts = 0 WHERE id = ?",
                     (row["content_hash"], row["id"]))


def _entry_properties(row: sqlite3.Row, project_page: str) -> dict:
    body = json.loads(row["body_json"])
    return {
        "Title": {"title": _title(redact.mask_text(body["issue"]["title"]))},
        "Project": {"relation": [{"id": project_page}]},
        "Dev Note": {"relation": [{"id": row["note_page"]}]},
        "Status": {"select": {"name": row["status"]}},
        "Created": {"date": {"start": _local_day(row["created_at"])}},
        "VibeLog ID": {"rich_text": [_text(row["id"])]},
    }


def publish_entry(conn: sqlite3.Connection, api: Client, config: dict, row: sqlite3.Row) -> bool:
    """항목 하나를 올린다 (노트 publish와 같은 순서). Notion 휴지통에 있어 건너뛰면 False."""
    source = ensure_troubleshooting(api, config)
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (row["project_id"],)).fetchone()
    properties = _entry_properties(row, _project_page(conn, api, config, project))

    page_id = row["notion_page_id"]
    if page_id and api.request("GET", f"/pages/{page_id}")["in_trash"]:
        _mark_entry_synced(conn, row)
        return False
    if not page_id:
        orphan = next(api.query(source, {"property": "VibeLog ID", "rich_text": {"equals": row["id"]}}), None)
        page_id = (orphan or _create_page(api, source, properties))["id"]
        _remember_entry_page(conn, row["id"], page_id)
        if not orphan:
            properties = None
    if properties:
        api.request("PATCH", f"/pages/{page_id}", {"properties": properties}, repeatable=True)

    _replace_toggle(api, page_id, to_blocks(note_mod.render_issue_page(json.loads(row["body_json"]))))
    _mark_entry_synced(conn, row)
    return True


def push_entries(conn: sqlite3.Connection, api: Client, config: dict, report: SyncReport) -> None:
    for row in _pending_entries(conn):
        title = _entry_title(row)
        try:
            if row["removed"]:
                if row["notion_page_id"]:
                    trash_page(api, row["notion_page_id"])
                with conn:
                    conn.execute("DELETE FROM troubleshooting WHERE id = ?", (row["id"],))
            elif publish_entry(conn, api, config, row):
                report.published.append(title)
            else:
                report.trashed.append(title)
        except NotionError as e:
            with conn:
                conn.execute("UPDATE troubleshooting SET sync_error = ?, sync_attempts = sync_attempts + 1 WHERE id = ?",
                             (str(e), row["id"]))
            report.failed.append((title, str(e)))
            if e.fatal:
                return


def entry_pages(conn: sqlite3.Connection, note_id: str) -> list[str]:
    """노트의 Troubleshooting 페이지 ID (forget이 노트를 지우기 전에 휴지통으로 보낸다)."""
    return [r[0] for r in conn.execute(
        "SELECT notion_page_id FROM troubleshooting WHERE note_id = ? AND notion_page_id IS NOT NULL", (note_id,))]


def pull(conn: sqlite3.Connection, api: Client, config: dict, report: SyncReport) -> None:
    """Dev Notes의 Status와 Title을 가져온다. Archived와 휴지통은 notes.archived로 표시하고 status는 그대로 둔다 (PRD 9장 보관).
    Title이 VibeLog가 보낸 값과 다르면 내가 고친 것이므로 notes.title에 저장한다 (PRD 9장 제목)."""
    listed = set()
    for page in api.query(config["notes_data_source_id"]):
        props = page["properties"]
        note_id = _plain(props["VibeLog ID"]["rich_text"])
        name = (props["Status"]["select"] or {}).get("name")
        listed.add(note_id)
        row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None or row["status"] == "pending" or not row["body_json"]:
            continue
        title = _plain(props["Title"]["title"]).strip()
        if title and title not in (_sent_title(row), row["title"]):  # 마스킹으로 달라진 것은 고친 게 아니다
            with conn:
                conn.execute("UPDATE notes SET title = ?, updated_at = ? WHERE id = ?", (title, db.now(), note_id))
            report.renamed.append(f"{_stored_title(row)} → {title}")
            row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        if name not in (*STATUS_FROM_NOTION, "Archived"):
            continue
        status, archived = STATUS_FROM_NOTION.get(name, row["status"]), int(name == "Archived")
        if (status, archived) == (row["status"], row["archived"]):
            continue
        with conn:
            conn.execute("UPDATE notes SET status = ?, archived = ?, updated_at = ? WHERE id = ?",
                         (status, archived, db.now(), note_id))
        report.pulled.append(f"{_stored_title(row)}: {name}")
    # 휴지통의 페이지는 조회 결과에 없다. 아직 보관으로 표시하지 않은 것만 하나씩 확인한다
    for row in conn.execute("SELECT * FROM notes WHERE archived = 0 AND notion_page_id IS NOT NULL").fetchall():
        if row["id"] in listed or not _page_gone(api, row["notion_page_id"]):
            continue
        with conn:
            conn.execute("UPDATE notes SET archived = 1, updated_at = ? WHERE id = ?", (db.now(), row["id"]))
        report.pulled.append(f"{_stored_title(row)}: 휴지통")


# ---------- 명령 본체 ----------

def run_push() -> SyncReport:
    """`vibelog note` 뒤에 밀린 노트를 올린다."""
    report = SyncReport()
    with db.open_db() as conn:
        try:
            push(conn, client(), load_config(), report)
        except NotionError as e:
            report.failed.append(("Notion", str(e)))
    return report


def run_pull() -> SyncReport:
    """재생성 전에 Notion의 승인 상태를 맞춘다."""
    report = SyncReport()
    with db.open_db() as conn:
        pull(conn, client(), load_config(), report)
    return report


def run_sync() -> SyncReport:
    """`vibelog sync`: 스풀 비우기 → 상태 가져오기 → 밀린 노트 게시."""
    from vibelog import ingest

    ingest.run_once()
    report = SyncReport()
    with db.open_db() as conn:
        try:
            api, config = client(), load_config()
            pull(conn, api, config, report)
            push(conn, api, config, report)
        except NotionError as e:
            report.failed.append(("Notion", str(e)))
    return report


def health() -> list[tuple[bool, str]]:
    """doctor용 (정상 여부, 설명). 설정돼 있으면 재시도 없이 한 번만 연결해 본다."""
    if not configured():
        return [(False, "Notion 설정 안 됨 (vibelog notion-setup <허브 페이지 URL>)")]
    try:
        client(retries=0).request("GET", f"/data_sources/{load_config()['notes_data_source_id']}")
        lines = [(True, "Notion 연결 정상")]
    except NotionError as e:
        lines = [(False, f"Notion 연결 실패: {e}")]
    with db.open_db() as conn:
        waiting = _pending(conn)
    if waiting:
        errors = [r["sync_error"] for r in waiting if r["sync_error"]]
        last = f", 마지막 오류: {errors[-1]}" if errors else ""
        lines.append((False, f"Notion 게시 대기 {len(waiting)}건 (vibelog sync){last}"))
    return lines
