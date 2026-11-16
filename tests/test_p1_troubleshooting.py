"""P1 인수 테스트: Troubleshooting DB (PRD v1.5 7장 "트러블슈팅", 8장, 9장, 12장 (P1) 항목).

테스트가 전제하는 구현 계약:
- 노트 JSON의 `troubleshooting[]`: title, symptom, cause, resolution, failure_refs[], fixed_refs[], evidence_refs[].
  없으면 빈 목록 (P1 이전 출력도 그대로 통과).
- note.check: failure_refs에 자료의 실패 명령(`[E<n>] 명령 · …실패`)이 없으면 항목을 버린다.
  status는 fixed_refs에 마지막 실패보다 뒤의 성공 명령이 있을 때만 "해결", 아니면 "미해결".
- 저장: troubleshooting 행(note_id, position, status, body_json{issue{..., status, failures[{ref, command, output}]}, note_title, refs}).
  노트 Markdown에는 "### 트러블슈팅" 섹션이 "### 시도와 실패"와 "### 검증" 사이에 들어간다.
- Notion: 허브 아래 "Troubleshooting" DB. 노트 게시 뒤 항목을 Dev Note·Project 관계로 올린다.

입력은 실제 Hook fixture(세션 afa7e60d 턴 1)에 실패·성공 명령을 끼운 것이다 (test_m3_note.bash_event).
실제 `claude -p`와 Notion은 호출하지 않는다.
"""

from __future__ import annotations

import json
from pathlib import Path

from conftest import cli, db
from test_m3_note import bash_event, body, ids, markdown, note_json, only_note, t1_session, use_claude
from test_m4_notion import _plain, api, hub, note_mod, session_id  # noqa: F401 (pytest fixture)

FAIL_OUTPUT = "E   ModuleNotFoundError: No module named 'httpx'\n1 error in 0.10s"


# ---------- 세션과 AI 출력 ----------

def ts_session(tmp_path: Path, fixed: bool = True, extra: list[dict] | None = None) -> Path:
    """세션 afa7e60d 턴 1에 실패한 pytest(와 고친 뒤 통과한 pytest)를 넣는다."""
    proj_dir = tmp_path / "a"
    proj_dir.mkdir()
    proj = proj_dir / "proj"
    events = [bash_event(proj, "uv run pytest -q", FAIL_OUTPUT, failed=True)]
    if fixed:
        events.append(bash_event(proj, "uv run pytest -q", "12 passed in 0.52s"))
    t1_session(proj_dir, extra=events + (extra or []))
    return proj


def failed(prompt: str) -> list[str]:
    return ids(prompt, r"\[(E\d+)\] 명령 · (?:테스트 · )?실패")


def succeeded(prompt: str) -> list[str]:
    return ids(prompt, r"\[(E\d+)\] 명령 · (?:테스트 · )?성공")


def issue(prompt: str, **overrides) -> dict:
    item = {
        "title": "httpx가 없어 테스트 수집 실패",
        "symptom": "pytest가 ModuleNotFoundError로 멈췄다",
        "cause": "개발 의존성에 httpx가 빠져 있었다",
        "resolution": "pyproject.toml에 httpx를 넣고 uv sync",
        "failure_refs": failed(prompt)[:1],
        "fixed_refs": succeeded(prompt)[-1:],
        "evidence_refs": failed(prompt)[:1],
    }
    item.update(overrides)
    return item


def with_issues(*make):
    """make: prompt → 항목 dict. 노트 출력 함수를 돌려준다."""
    return lambda prompt: note_json(prompt, troubleshooting=[m(prompt) for m in make])


def rows(home: Path) -> list[dict]:
    conn = db(home)
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM troubleshooting ORDER BY position")]
    finally:
        conn.close()


def ts_pages(fake) -> list[dict]:
    source = fake.source_named("Troubleshooting")
    return [p for p in fake.pages.values() if p.get("source") == source and source]


# ---------- 노트와 로컬 DB ----------

# PRD 12 (P1): 실패한 명령을 근거로 한 항목이 노트와 troubleshooting 테이블에 저장되고, 실패 명령과 오류 출력이 함께 남는다.
def test_failed_command_becomes_troubleshooting_entry(home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path)
    fake = use_claude(monkeypatch, note_mod, with_issues(issue))

    cli("note")

    assert failed(fake.calls[0]["prompt"]), "실패 명령이 자료에 `명령 · … 실패`로 들어가야 한다"
    (item,) = body(home)["note"]["troubleshooting"]
    assert item["status"] == "해결" and item["inferred"] is False
    (row,) = rows(home)
    note = only_note(home)
    assert row["note_id"] == note["id"] and row["project_id"] == note["project_id"] and row["position"] == 0
    assert row["status"] == "해결" and row["content_hash"]
    data = json.loads(row["body_json"])
    assert data["issue"]["title"] == "httpx가 없어 테스트 수집 실패"
    (failure,) = data["issue"]["failures"]
    assert failure["command"] == "uv run pytest -q" and "ModuleNotFoundError" in failure["output"]

    md = markdown(home, note["id"])
    assert md.index("### 시도와 실패") < md.index("### 트러블슈팅") < md.index("### 검증")
    section = md.split("### 트러블슈팅")[1].split("\n### ")[0]
    assert "httpx가 없어 테스트 수집 실패" in section and "해결" in section and "ModuleNotFoundError" in section


def test_note_without_troubleshooting_still_works(home, tmp_path, monkeypatch, note_mod):
    """P1 이전 형식의 출력(troubleshooting 없음)도 통과하고, 섹션은 '(없음)'이다."""
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, note_json)

    cli("note")

    assert body(home)["note"]["troubleshooting"] == [] and rows(home) == []
    section = markdown(home, only_note(home)["id"]).split("### 트러블슈팅")[1].split("\n### ")[0]
    assert "(없음)" in section


# PRD 12 (P1): 실패한 명령을 가리키지 않는 항목은 저장되지 않는다.
def test_entry_without_failed_command_is_dropped(home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(
        lambda p: issue(p, title="성공 명령만 가리킴", failure_refs=succeeded(p)),
        lambda p: issue(p, title="질문만 가리킴", failure_refs=ids(p, r"\[(E\d+)\] 질문")[:1]),
        lambda p: issue(p, title="없는 ID", failure_refs=["E999"]),
        lambda p: issue(p, title="근거 없음", failure_refs=[]),
        lambda p: issue(p, title="진짜 실패", failure_refs=[*failed(p), "E999"]),
    ))

    cli("note")

    items = body(home)["note"]["troubleshooting"]
    assert [i["title"] for i in items] == ["진짜 실패"]
    assert len(items[0]["failure_refs"]) == 1 and "E999" not in items[0]["failure_refs"]
    assert [json.loads(r["body_json"])["issue"]["title"] for r in rows(home)] == ["진짜 실패"]


# PRD 12 (P1): 마지막 실패 뒤에 성공한 명령 근거가 없으면 상태는 "미해결"이고, 근거 없는 원인 설명은 "추론"이다.
def test_unresolved_without_later_success(home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path, fixed=False)
    use_claude(monkeypatch, note_mod, with_issues(
        lambda p: issue(p, resolution="고쳤고 테스트도 통과했다", fixed_refs=succeeded(p), evidence_refs=[])))

    cli("note")

    (item,) = body(home)["note"]["troubleshooting"]
    assert item["status"] == "미해결" and item["fixed_refs"] == []
    assert item["inferred"] is True
    assert rows(home)[0]["status"] == "미해결"
    section = markdown(home, only_note(home)["id"]).split("### 트러블슈팅")[1].split("\n### ")[0]
    assert "미해결" in section and "(추론)" in section


def test_success_before_the_failure_does_not_resolve(home, tmp_path, monkeypatch, note_mod):
    """세션의 앞선 성공 명령(PRD.md 이동)을 해결 근거로 대도 '해결'이 아니다."""
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(lambda p: issue(p, fixed_refs=succeeded(p)[:1])))

    cli("note")

    assert body(home)["note"]["troubleshooting"][0]["status"] == "미해결"


# PRD 12 (P1): 제외 경로를 다룬 실패 명령의 출력은 항목에 들어가지 않는다.
def test_excluded_command_output_stays_out_of_entry(home, tmp_path, monkeypatch, note_mod):
    secret = "SUPERSECRETVALUE"
    proj_dir = tmp_path / "a"
    proj_dir.mkdir()
    proj = proj_dir / "proj"
    t1_session(proj_dir, extra=[bash_event(proj, "cat .env && false", f"API_KEY_PLAIN={secret}", failed=True)])
    use_claude(monkeypatch, note_mod, with_issues(issue))

    cli("note")

    (row,) = rows(home)
    (failure,) = json.loads(row["body_json"])["issue"]["failures"]
    assert failure["command"] == "cat .env && false"
    assert secret not in row["body_json"] and secret not in markdown(home, only_note(home)["id"])


def test_regenerated_note_replaces_entries(home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(issue, lambda p: issue(p, title="두 번째")))
    cli("note")
    first = rows(home)

    use_claude(monkeypatch, note_mod, with_issues(lambda p: issue(p, title="고친 제목")))
    cli("note", "--session", session_id(home))

    (row,) = rows(home)
    assert row["id"] == first[0]["id"] and json.loads(row["body_json"])["issue"]["title"] == "고친 제목"


# ---------- Notion ----------

def test_setup_creates_troubleshooting_database(api, home):
    cli("notion-setup", "0123456789abcdef0123456789abcdef")

    source = api.source_named("Troubleshooting")
    props = api.sources[source]["properties"]
    assert {k: v["type"] for k, v in props.items()} == {
        "Title": "title", "Project": "relation", "Dev Note": "relation", "Status": "select", "Created": "date",
        "VibeLog ID": "rich_text"}
    assert props["Project"]["relation"]["data_source_id"] == api.source_named("Projects")
    assert props["Dev Note"]["relation"]["data_source_id"] == api.source_named("Dev Notes")
    assert [o["name"] for o in props["Status"]["select"]["options"]] == ["해결", "미해결"]
    assert json.loads((home / "notion.json").read_text(encoding="utf-8"))["troubleshooting_data_source_id"] == source


# PRD 12 (P1): 항목이 Dev Note·Project 관계로 게시되고, 두 번 게시해도 페이지는 항목당 1개다.
def test_entry_is_published_with_relations_once(hub, home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(issue))
    cli("note")

    (page,) = ts_pages(hub)
    (note_page,) = hub.note_pages()
    (project,) = hub.project_pages()
    (row,) = rows(home)
    props = page["properties"]
    assert row["notion_page_id"] == page["id"] and row["synced_hash"] == row["content_hash"]
    assert _plain(props["Title"]["title"]) == "httpx가 없어 테스트 수집 실패"
    assert props["Status"]["select"]["name"] == "해결"
    assert props["Dev Note"]["relation"] == [{"id": note_page["id"]}]
    assert props["Project"]["relation"] == [{"id": project["id"]}]
    assert _plain(props["VibeLog ID"]["rich_text"]) == row["id"]
    top = hub.tree(page["id"])
    assert [b["type"] for b in top] == ["heading_2", "paragraph", "toggle"]
    text = hub.text_of(hub.toggle(page["id"])["id"])
    assert "ModuleNotFoundError" in text and "uv run pytest -q" in text and "httpx를 넣고" in text

    cli("sync")
    cli("note", "--session", session_id(home))
    cli("sync")
    assert len(ts_pages(hub)) == 1


def test_sync_with_nothing_new_sends_no_troubleshooting_writes(hub, home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(issue))
    cli("note")
    hub.requests.clear()

    cli("sync")

    assert {(m, p.split("/")[-1]) for m, p, _ in hub.requests} == {("POST", "query")}


def test_crash_after_entry_create_does_not_duplicate(hub, home, tmp_path, monkeypatch, note_mod):
    from typer.testing import CliRunner
    from vibelog import notion
    from vibelog.cli import app

    original = notion._remember_entry_page

    def die(*args):
        raise SystemExit("죽음")

    monkeypatch.setattr(notion, "_remember_entry_page", die)
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(issue))
    CliRunner().invoke(app, ["note"])
    assert rows(home)[0]["notion_page_id"] is None and len(ts_pages(hub)) == 1

    monkeypatch.setattr(notion, "_remember_entry_page", original)
    cli("sync")

    (page,) = ts_pages(hub)
    assert rows(home)[0]["notion_page_id"] == page["id"]


# PRD 12 (P1): DB 2개로 설정된 기존 허브에서 게시하면 Troubleshooting DB가 만들어진다.
def test_old_two_database_hub_gets_troubleshooting_database(hub, home, tmp_path, monkeypatch, note_mod):
    from vibelog import notion

    source = hub.source_named("Troubleshooting")
    database = next(d for d, v in hub.databases.items() if v["data_sources"][0]["id"] == source)
    del hub.sources[source], hub.databases[database], hub.blocks[database]
    hub.children["0123456789abcdef0123456789abcdef"].remove(database)
    config = notion.load_config()
    del config["troubleshooting_data_source_id"]
    notion.save_config(config)

    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(issue))
    cli("note")

    assert len(hub.databases) == 3 and len(ts_pages(hub)) == 1
    assert notion.load_config()["troubleshooting_data_source_id"] == hub.source_named("Troubleshooting")


# PRD 12 (P1): 노트를 다시 만들어 항목이 줄면 남은 항목의 페이지는 휴지통으로 간다.
def test_fewer_entries_after_regeneration_trash_extra_pages(hub, home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(issue, lambda p: issue(p, title="두 번째")))
    cli("note")
    pages = {_plain(p["properties"]["Title"]["title"]): p for p in ts_pages(hub)}
    assert set(pages) == {"httpx가 없어 테스트 수집 실패", "두 번째"}

    use_claude(monkeypatch, note_mod, with_issues(issue))
    cli("note", "--session", session_id(home))

    assert pages["두 번째"]["in_trash"] is True and pages["httpx가 없어 테스트 수집 실패"]["in_trash"] is False
    assert len(rows(home)) == 1


# PRD 12 (P1): `forget`은 항목 페이지도 휴지통으로 보낸다.
def test_forget_trashes_troubleshooting_pages(hub, home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(issue))
    cli("note")
    (page,) = ts_pages(hub)

    cli("forget", "--session", session_id(home)[:8], "--yes")

    assert page["in_trash"] is True and rows(home) == []


def test_entry_page_has_no_secrets(hub, home, tmp_path, monkeypatch, note_mod):
    token = "ghp_" + "A1b2C3d4E5" * 4
    proj_dir = tmp_path / "a"
    proj_dir.mkdir()
    proj = proj_dir / "proj"
    t1_session(proj_dir, extra=[bash_event(proj, "uv run pytest -q", f"GITHUB_TOKEN={token}\n1 failed", failed=True)])
    use_claude(monkeypatch, note_mod, with_issues(lambda p: issue(p, symptom=f"토큰 {token}이 출력됨")))
    cli("note")

    (page,) = ts_pages(hub)
    assert token not in json.dumps(page, ensure_ascii=False)
    assert token not in hub.text_of(page["id"]) and token not in rows(home)[0]["body_json"]


def test_export_includes_troubleshooting(home, tmp_path, monkeypatch, note_mod):
    ts_session(tmp_path)
    use_claude(monkeypatch, note_mod, with_issues(issue))
    cli("note")
    out = tmp_path / "export.json"

    cli("export", "--output", str(out))

    (row,) = json.loads(out.read_text(encoding="utf-8"))["troubleshooting"]
    assert row["body_json"]["issue"]["title"] == "httpx가 없어 테스트 수집 실패"


def test_color_codes_are_removed_from_command_output(home, tmp_path, monkeypatch, note_mod):
    """실사용: Playwright 출력의 ANSI 색상 코드가 Notion에 `[2m` 같은 잔해로 보였다."""
    proj_dir = tmp_path / "a"
    proj_dir.mkdir()
    output = "Error: \x1b[2mexpect(\x1b[22m\x1b[31mreceived\x1b[39m\x1b[2m)\x1b[22m\n1 failed"
    t1_session(proj_dir, extra=[bash_event(proj_dir / "proj", "npx playwright test", output, failed=True)])
    fake = use_claude(monkeypatch, note_mod, with_issues(issue))

    cli("note")

    (failure,) = json.loads(rows(home)[0]["body_json"])["issue"]["failures"]
    assert "Error: expect(received)" in failure["output"] and "\x1b" not in failure["output"]
    assert "\x1b" not in fake.calls[0]["prompt"] and "expect(received)" in fake.calls[0]["prompt"]
    assert "\x1b" not in markdown(home, only_note(home)["id"])
