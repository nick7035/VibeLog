"""vibelog 명령 (typer). M1: add, pause, resume, install-hooks, doctor. M2: doctor에 스냅샷 상태. M3: note, sessions.
M4: notion-setup, sync, doctor에 Notion 상태. M5: move, forget, export."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape

import typer

from vibelog import db

app = typer.Typer(no_args_is_help=True, add_completion=False, help="VibeLog: AI 코딩 작업을 근거 있는 개발 기록으로")


def _fail(message: str) -> None:
    typer.echo(message, err=True)
    raise typer.Exit(1)


def repo_fingerprint(root: Path) -> str | None:
    """첫 커밋 해시 (여러 개면 정렬 후 첫 번째). Git이 아니거나 커밋이 없으면 None."""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "rev-list", "--max-parents=0", "HEAD"],
            shell=False, capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    roots = sorted(line.strip() for line in out.stdout.splitlines() if line.strip())
    return roots[0] if out.returncode == 0 and roots else None


def _same(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def _find_project(conn: sqlite3.Connection, target: str) -> sqlite3.Row | None:
    """경로 또는 이름으로 프로젝트를 찾는다."""
    rows = conn.execute("SELECT * FROM projects").fetchall()
    if Path(target).exists():
        for row in rows:
            if _same(row["root_path"], target):
                return row
    by_name = [r for r in rows if r["name"].lower() == target.lower()]
    if len(by_name) > 1:
        _fail(f"이름이 '{target}'인 프로젝트가 여러 개입니다. 경로로 지정하세요.")
    return by_name[0] if by_name else None


@app.command()
def add(path: Path = typer.Argument(..., help="수집할 프로젝트 폴더")) -> None:
    """프로젝트를 등록한다. 등록한 폴더의 이벤트만 수집된다."""
    if not path.is_dir():
        _fail(f"폴더가 없습니다: {path}")
    root = path.resolve()

    with db.open_db() as conn:
        for row in conn.execute("SELECT * FROM projects").fetchall():
            if _same(row["root_path"], root):
                typer.echo(f"이미 등록된 프로젝트입니다: {row['name']} ({row['root_path']})")
                return

        fingerprint = repo_fingerprint(root)
        if fingerprint:
            same_repo = conn.execute(
                "SELECT * FROM projects WHERE repo_fingerprint = ? ORDER BY created_at", (fingerprint,)
            ).fetchall()
            # 기존 경로가 사라졌으면 폴더 이동, 남아 있으면 복제본(clone, worktree)으로 본다
            for row in same_repo:
                if Path(row["root_path"]).exists():
                    continue
                typer.echo(f"같은 리포의 프로젝트 '{row['name']}'가 있고, 기존 경로가 없습니다: {row['root_path']}")
                if typer.confirm("기존 프로젝트 이동으로 연결할까요?", default=True):
                    conn.execute("UPDATE projects SET root_path = ? WHERE id = ?", (str(root), row["id"]))
                    db.write_registry(conn)
                    typer.echo(f"연결했습니다: {row['name']} → {root}")
                    return
                break

        project_id = db.new_id()
        conn.execute(
            "INSERT INTO projects (id, root_path, repo_fingerprint, name, created_at) VALUES (?, ?, ?, ?, ?)",
            (project_id, str(root), fingerprint, root.name, db.now()),
        )
        db.write_registry(conn)
    note = "" if fingerprint else " (Git 커밋 없음: 코드 근거 제한)"
    typer.echo(f"등록했습니다: {root.name} ({root}){note}")


@app.command()
def move(old: str = typer.Argument(..., help="등록된 이전 경로"), new: Path = typer.Argument(..., help="옮긴 폴더")) -> None:
    """프로젝트 폴더를 옮겼다고 알린다. Git이 아닌 폴더처럼 `add`가 알아보지 못할 때 쓴다."""
    if not new.is_dir():
        _fail(f"폴더가 없습니다: {new}")
    root = new.resolve()
    with db.open_db() as conn:
        rows = conn.execute("SELECT * FROM projects").fetchall()
        project = next((r for r in rows if _same(r["root_path"], old)), None)
        if project is None:
            _fail(f"등록되지 않은 경로입니다: {old}")
        taken = next((r for r in rows if _same(r["root_path"], root)), None)
        if taken is not None:
            _fail(f"이미 등록된 경로입니다: {taken['name']} ({root})")
        conn.execute("UPDATE projects SET root_path = ? WHERE id = ?", (str(root), project["id"]))
        db.write_registry(conn)
    typer.echo(f"연결했습니다: {project['name']} → {root}")


def _set_capture(project: Optional[str], enabled: bool) -> None:
    with db.open_db() as conn:
        if project is None:
            targets = conn.execute("SELECT * FROM projects").fetchall()
            if not targets:
                _fail("등록된 프로젝트가 없습니다.")
        else:
            row = _find_project(conn, project)
            if row is None:
                _fail(f"등록되지 않은 프로젝트입니다: {project}")
            targets = [row]
        conn.executemany(
            "UPDATE projects SET capture_enabled = ? WHERE id = ?",
            [(int(enabled), r["id"]) for r in targets],
        )
        db.write_registry(conn)
    verb = "다시 수집합니다" if enabled else "수집을 멈췄습니다"
    for r in targets:
        typer.echo(f"{verb}: {r['name']} ({r['root_path']})")


@app.command()
def pause(project: Optional[str] = typer.Argument(None, help="경로 또는 이름. 생략하면 전체")) -> None:
    """수집을 일시정지한다. 일시정지 중 이벤트는 스풀에도 남지 않는다."""
    _set_capture(project, enabled=False)


@app.command()
def resume(project: Optional[str] = typer.Argument(None, help="경로 또는 이름. 생략하면 전체")) -> None:
    """일시정지한 수집을 다시 켠다."""
    _set_capture(project, enabled=True)


# ---------- note ----------

@app.command()
def note(
    session: Optional[str] = typer.Option(None, "--session", help="세션 id (앞부분만 써도 됨)"),
    commit: Optional[str] = typer.Option(None, "--commit", help="커밋 sha. 현재 폴더의 프로젝트에서 찾는다"),
    since: Optional[str] = typer.Option(None, "--since", help="최근 기간 (예: 30m, 2h, 1d)"),
    force: bool = typer.Option(False, "--force", help="Published 노트도 다시 만든다 (토글 안을 덮어씀)"),
    allow_large: bool = typer.Option(False, "--allow-large", help="자료가 기준(300KB)을 넘어도 만든다 (사용량을 많이 씀)"),
) -> None:
    """작업 단위 개발 기록 노트를 만들고 Notion에 Draft로 올린다. 기본: 오늘 끝난 세션 중 노트가 없는 것."""
    from vibelog import note as note_mod
    from vibelog import notion

    if sum(x is not None for x in (session, commit, since)) > 1:
        _fail("--session, --commit, --since 중 하나만 지정하세요.")
    online = notion.configured()
    if online and (session or commit):  # 방금 승인한 노트를 덮어쓰지 않도록 상태부터 맞춘다
        try:
            _echo_sync(notion.run_pull())
        except notion.NotionError as e:
            typer.echo(f"[!!] Notion 상태를 가져오지 못했습니다: {e}")
    try:
        report = note_mod.run(session=session, commit=commit, since=since, progress=typer.echo, force=force, allow_large=allow_large)
    except note_mod.ScopeError as e:
        _fail(str(e))
    for label in report.skipped:
        typer.echo(f"건너뜀: {label}")
    for label, path in report.created:
        typer.echo(f"노트 생성: {label} → {path}")
    for label, error in report.failed:
        typer.echo(f"[!!] 생성 실패, 다음 `vibelog note`에서 다시 시도: {label}: {error}")
    if not (report.created or report.failed):
        typer.echo("만들 노트가 없습니다.")
    if online:
        _echo_sync(notion.run_push())
    elif report.created:
        typer.echo("Notion 설정이 없어 로컬에만 저장했습니다 (vibelog notion-setup <허브 페이지 URL>).")


# ---------- Notion ----------

def _echo_sync(report) -> None:
    for title in report.published:
        typer.echo(f"Notion 게시: {title}")
    for title in report.trashed:
        typer.echo(f"건너뜀: {title} (Notion 휴지통에 있음)")
    for change in report.pulled:
        typer.echo(f"상태 반영: {change}")
    for change in report.renamed:
        typer.echo(f"제목 반영: {change}")
    for title, error in report.failed:
        typer.echo(f"[!!] Notion 실패, 다음 `vibelog sync`에서 다시 시도: {title}: {error}")


@app.command("notion-setup")
def notion_setup(
    hub: str = typer.Argument(..., help="integration을 연결한 허브 페이지의 URL 또는 ID"),
    new_token: bool = typer.Option(False, "--new-token", help="저장된 토큰이 있어도 새로 입력한다"),
) -> None:
    """토큰을 자격 증명 관리자에 저장하고, 허브 아래 Projects·Dev Notes를 만든다 (있으면 재사용)."""
    from vibelog import notion

    saved = None if new_token else notion.get_token()
    token = saved or typer.prompt("Notion integration 토큰", hide_input=True).strip()
    try:
        notion.setup(hub, token)
    except (notion.NotionError, ValueError) as e:
        _fail(f"Notion 설정 실패: {e}")
    if token != saved:
        notion.set_token(token)
    typer.echo(f"Notion 설정 완료: {notion.config_path()}")


@app.command()
def sync() -> None:
    """Notion의 승인 상태를 DB에 반영하고, 밀린 노트를 게시한다."""
    from vibelog import notion

    if not notion.configured():
        _fail("Notion 설정이 없습니다. `vibelog notion-setup <허브 페이지 URL>`을 먼저 실행하세요.")
    report = notion.run_sync()
    _echo_sync(report)
    if not (report.published or report.trashed or report.pulled or report.renamed or report.failed):
        typer.echo("동기화할 것이 없습니다.")


SESSION_TEXT = 50  # sessions 마지막 칸(노트 제목·질문) 최대 글자 수


@app.command()
def sessions(limit: int = typer.Option(15, "--limit", help="보여줄 세션 수")) -> None:
    """최근 세션을 한 줄씩 보여준다. 둘째 칸(8자리)을 `vibelog note --session`에 쓴다.

    도구 뒤의 *는 진행 중인 세션. 노트 칸의 `+3 (변경 1)`은 노트 뒤에 늘어난 턴 수와 그 턴들의 파일 변경 수로,
    `vibelog note --session`으로 다시 만들면 사라진다. 마지막 칸은 노트 제목(Notion 페이지와 같음), 노트가 없으면 첫 질문.
    """
    from vibelog import note as note_mod

    with db.open_db() as conn:
        rows = note_mod.list_sessions(conn, limit)
    if not rows:
        typer.echo("수집된 세션이 없습니다.")
        return
    width = max(len(r["project"]) for r in rows)
    notes = [_note_cell(r) for r in rows]
    note_width = max(9, *(len(n) for n in notes))
    for r, note_text in zip(rows, notes):
        tool = r["tool"] + ("*" if r["status"] == "active" else "")
        text = " ".join((r["title"] or r["question"]).split())
        text = text if len(text) <= SESSION_TEXT else text[:SESSION_TEXT - 1] + "…"
        typer.echo(f"{r['started']}  {r['id']}  {r['project']:<{width}}  {tool:<7} {note_text:<{note_width}}  {text}")


def _note_cell(row: dict) -> str:
    """노트 상태 + 노트 뒤에 늘어난 턴 (v1.12): `draft +3 (변경 1)`, 변경이 없으면 `draft +3`."""
    if not row["new_turns"]:
        return row["note"]
    cell = f"{row['note']} +{row['new_turns']}"
    return cell + (f" (변경 {row['new_changes']})" if row["new_changes"] else "")


@app.command()
def search(
    terms: list[str] = typer.Argument(..., help="찾을 말 (여러 개면 모두 들어간 항목만). 오류 메시지 일부를 쓰면 된다"),
    project: Optional[str] = typer.Option(None, "--project", help="프로젝트 이름"),
    limit: int = typer.Option(10, "--limit", help="보여줄 항목 수"),
) -> None:
    """지난 트러블슈팅 항목을 찾는다 (로컬 DB만 읽음). 최신순으로 원인과 해결을 보여준다."""
    from vibelog import note as note_mod

    with db.open_db() as conn:
        found = note_mod.search_troubleshooting(conn, terms, project, limit)
    if not found:
        typer.echo("찾지 못했습니다.")
        return
    for i, r in enumerate(found):
        if i:
            typer.echo("")
        typer.echo(f"{r['date']}  {r['project']}  {r['status']}  {' '.join(r['title'].split())}")
        typer.echo(f"  원인: {' '.join(r['cause'].split())}")
        typer.echo(f"  해결: {' '.join(r['resolution'].split()) or '(아직 못 풀었음)'}")
        if r["note"]:
            typer.echo(f"  노트: {r['note']}")
        if r["notion_page_id"]:
            typer.echo(f"  Notion: {_notion_url(r['notion_page_id'])}")


def _notion_url(page_id: str) -> str:
    return f"https://www.notion.so/{page_id.replace('-', '')}"


def _one_line(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= SESSION_TEXT else text[:SESSION_TEXT - 1] + "…"


@app.command()
def week(last: bool = typer.Option(False, "--last", help="지난 주를 본다")) -> None:
    """주간 회고: 이번 주 승인 수와 정리할 것(Draft, 노트가 없는 세션, 미해결 트러블슈팅)을 보여준다 (로컬 DB만 읽음)."""
    from vibelog import note as note_mod

    with db.open_db() as conn:
        r = note_mod.week_review(conn, last)
    typer.echo(f"{r['monday']:%Y-%m-%d} ~ {r['sunday']:%m-%d} ({'이번 주' if r['current'] else '지난 주'})")
    typer.echo(f"승인: {r['approved']}/{r['goal']}")
    typer.echo("최근 4주 (월요일 기준): " + " · ".join(f"{m:%m-%d} {n}개" for m, n in r["recent"]))
    typer.echo(f"목표 연속 달성: {r['streak']}주")
    typer.echo("(승인 상태는 마지막 vibelog note/sync 때 Notion에서 가져온 값)")

    def items(name: str, rows: list[dict], hint: str = "") -> None:
        typer.echo("")
        if not rows:
            typer.echo(f"{name} 없음")
            return
        typer.echo(f"{name} {len(rows)}개{hint}")
        width = max(len(x["project"]) for x in rows)
        for x in rows:
            if "id" in x:
                tool = x["tool"] + ("*" if x["status"] == "active" else "")
                typer.echo(f"  {x['started']}  {x['id']}  {x['project']:<{width}}  {tool:<7}  {_one_line(x['question'])}")
                continue
            typer.echo(f"  {x['date']}  {x['project']:<{width}}  {_one_line(x['title'])}")
            if x["notion_page_id"]:
                typer.echo(f"         {_notion_url(x['notion_page_id'])}")

    items("정리할 Draft", r["drafts"])
    items("노트가 없는 세션", r["sessions"], " (vibelog note --session <id>)")
    items("미해결 트러블슈팅", r["issues"])


# ---------- 데이터 정리 ----------

def _trash_notes(conn: sqlite3.Connection, notes: list[sqlite3.Row]) -> None:
    """노트를 하나씩 Notion 휴지통으로 보내고 지운다. 실패하면 멈춘다.

    로컬을 먼저 지우면 페이지 ID를 잃어 Notion에 내용이 영영 남는다. 이미 끝낸 노트는 지워져 있으므로 다시 실행하면 이어진다.
    """
    from vibelog import notion

    pages = {n["id"]: [*notion.entry_pages(conn, n["id"]), *([n["notion_page_id"]] if n["notion_page_id"] else [])]
             for n in notes}  # Troubleshooting 항목 페이지를 먼저, 노트 페이지를 마지막에
    total = sum(len(p) for p in pages.values())
    online = bool(total) and notion.configured()
    if total and not online:
        typer.echo(f"[!!] Notion 설정이 없어 페이지 {total}개는 Notion에 그대로 남습니다.")
    api = notion.client() if online else None
    for note in notes:
        for page_id in pages[note["id"]] if online else []:
            notion.trash_page(api, page_id)
        with conn:
            db.delete_note(conn, note["id"])


@app.command()
def forget(
    session: str = typer.Option(..., "--session", help="세션 id (앞부분만 써도 됨)"),
    notes_only: bool = typer.Option(False, "--notes-only", help="세션 기록은 남기고 노트만 지운다"),
    yes: bool = typer.Option(False, "--yes", "-y", help="확인을 묻지 않는다"),
) -> None:
    """세션을 DB와 스풀에서 지우고, 그 내용이 들어간 노트를 지운다 (Notion 페이지는 휴지통으로). 되돌릴 수 없다.

    --notes-only면 노트만 지운다. 이후 `vibelog note`로 다시 만들 수 있다."""
    from vibelog import ingest
    from vibelog import note as note_mod
    from vibelog import notion

    if not notes_only:
        ingest.run_once()  # 스풀에만 있는 이벤트도 지울 수 있게 먼저 DB로 옮긴다
    with db.open_db() as conn:
        conn.execute("PRAGMA secure_delete = ON")  # 지운 내용이 DB 파일의 빈 페이지에 남지 않게
        try:
            row = note_mod.find_session(conn, session)
        except note_mod.ScopeError as e:
            _fail(str(e))
        label = row["external_session_id"][:8]
        turns = conn.execute("SELECT COUNT(*) FROM turns WHERE session_id = ?", (row["id"],)).fetchone()[0]
        notes = db.session_notes(conn, row["id"])
        if notes_only and not notes:
            typer.echo(f"세션 {label}: 지울 노트가 없습니다.")
            return
        what = f"노트 {len(notes)}개" if notes_only else f"턴 {turns}개, 노트 {len(notes)}개"
        typer.echo(f"세션 {label}: {what}를 지웁니다.")
        for n in notes:
            mixed = json.loads(n["scope_json"])["kind"] != "session"
            typer.echo(f"  노트 {n['id']}" + (" (다른 세션의 내용이 섞여 있어도 통째로 지움)" if mixed else ""))
        if row["status"] == "active" and not notes_only:
            typer.echo("[!!] 진행 중인 세션입니다. 이후 이벤트는 새로 수집됩니다.")
        if not yes and not typer.confirm("되돌릴 수 없습니다. 지울까요?", default=False):
            typer.echo("취소했습니다.")
            return
        try:
            _trash_notes(conn, notes)
        except notion.NotionError as e:
            stopped = "노트 삭제를 멈췄습니다" if notes_only else "세션을 지우지 않았습니다"
            _fail(f"Notion 페이지를 휴지통으로 보내지 못해 {stopped}: {e}\n연결을 확인하고 다시 실행하세요.")
        if notes_only:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            typer.echo(f"지웠습니다: 세션 {label}의 노트 {len(notes)}개 (세션 기록은 그대로)")
            return
        with conn:
            db.delete_session(conn, row["id"])
        spooled = db.delete_spool(row["external_session_id"])
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # WAL에 남은 사본도 비운다
    typer.echo(f"지웠습니다: 세션 {label}, 노트 {len(notes)}개, 스풀 파일 {spooled}개")


@app.command()
def export(output: Optional[Path] = typer.Option(None, "--output", "-o", help="저장할 파일. 기본: 데이터 폴더의 exports")) -> None:
    """모든 데이터를 JSON 파일 하나로 내보낸다."""
    from vibelog import ingest

    ingest.run_once()
    # 기본 위치가 현재 폴더면 리포 안에 생겨 다음 스냅샷에 들어간다
    path = output or db.home() / "exports" / f"vibelog-export-{datetime.now():%Y%m%d-%H%M%S}.json"
    with db.open_db() as conn:
        data = db.export_data(conn)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(path, data)
    typer.echo(f"내보냈습니다: {path} (세션 {len(data['sessions'])}, 턴 {len(data['turns'])}, 노트 {len(data['notes'])})")


# ---------- install-hooks ----------

HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd")
TOOL_EVENTS = ("PostToolUse", "PostToolUseFailure")  # matcher가 필요한 이벤트
HOOK_TIMEOUT = 5  # 초 (PRD 5장)
TASK_NAME = "VibeLogIngest"


CODEX_HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd")  # PRD 5장 Codex 열
CODEX_TIMEOUTS = {"SessionEnd": 3}  # Codex는 SessionEnd Hook timeout을 3초로 제한한다
AGY_HOOK_EVENTS = ("SessionStart", "PreInvocation", "PostToolUse", "Stop")  # PRD 5장 Antigravity CLI
AGY_HOOK_NAME = "vibelog"  # agy hooks.json은 이름 붙은 Hook의 모음이다


def claude_settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def codex_hooks_path() -> Path:
    return Path.home() / ".codex" / "hooks.json"


def agy_hooks_path() -> Path:
    return Path.home() / ".gemini" / "config" / "hooks.json"


def agy_installed() -> bool:
    return (Path.home() / ".gemini" / "antigravity-cli").is_dir()


def hook_script() -> Path:
    from vibelog import hook

    return Path(hook.__file__).resolve()


def _arg(path: Path) -> str:
    """bash·cmd·PowerShell 어디서든 통하도록 / 구분자, 공백이 있을 때만 따옴표."""
    s = Path(path).as_posix()
    return f'"{s}"' if " " in s else s


def hook_command() -> str:
    return f"{_arg(Path(sys.executable))} {_arg(hook_script())} --provider claude"


def codex_hook_command(python: Path | None = None, script: Path | None = None) -> str:
    """Codex는 Hook 명령을 PowerShell로 실행한다. 따옴표로 시작하면 파서 오류라 공백이 있으면 `& `를 앞에 붙인다."""
    command = f"{_arg(python or Path(sys.executable))} {_arg(script or hook_script())} --provider codex"
    return f"& {command}" if command.startswith('"') else command


def agy_hook_command(python: Path | None = None, script: Path | None = None) -> str:
    """agy는 Hook 명령을 `cmd /c`로 실행하면서 안쪽 따옴표를 `\\"`로 바꿔 깨뜨린다. 그래서 따옴표를 쓰지 않는다.

    경로에 공백이 있으면 Python 폴더로 옮겨 가서 실행한다 (`cd`는 공백을 따옴표 없이 받는다. hook.py는 입력의 cwd를 쓰므로
    작업 폴더가 바뀌어도 된다). hook.py 경로에도 공백이 있으면 그 폴더에서 본 상대 경로를 쓰고, 그래도 공백이 남으면 ValueError.
    """
    python, script = Path(python or sys.executable), Path(script or hook_script())
    if " " not in f"{python}{script}":
        return f"{python.as_posix()} {script.as_posix()} --provider agy"
    target = script.as_posix()
    if " " in target and script.drive.lower() == python.drive.lower():
        target = Path(os.path.relpath(script, python.parent)).as_posix()
    if " " in target or " " in python.name:
        raise ValueError(f"agy Hook 명령은 공백이 있는 경로를 쓸 수 없습니다: {script}")
    return f"cd /d {python.parent} && .\\{python.name} {target} --provider agy"


def _agy_command_files(command: str) -> list[str]:
    """agy Hook 명령이 쓰는 Python과 hook.py의 경로 (doctor용)."""
    moved = re.match(r"cd /d (.+) && \.\\(\S+) (\S+)", command)
    if not moved:
        return command.split()[:2]
    folder, python, script = moved.groups()
    return [os.path.join(folder, python), os.path.normpath(os.path.join(folder, script))]


def _agy_spec(command: str) -> dict:
    handler = {"type": "command", "command": command, "timeout": HOOK_TIMEOUT}
    return {event: [{"matcher": "*", "hooks": [handler]}] if event == "PostToolUse" else [handler]
            for event in AGY_HOOK_EVENTS}


def _agy_handlers(spec: dict, event: str) -> list[dict]:
    entries = spec.get(event, []) if isinstance(spec, dict) else []
    return [h for e in entries if isinstance(e, dict) for h in (e.get("hooks", []) if "matcher" in e else [e])]


def _read_agy_hooks(path: Path) -> dict:
    """agy hooks.json을 읽는다. 처음 건드릴 때 백업을 남긴다. 형식이 이상하면 아무것도 쓰지 않고 멈춘다."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except json.JSONDecodeError as e:
        _fail(f"{path}가 올바른 JSON이 아니라서 건드리지 않았습니다: {e}")
    if not isinstance(data, dict):
        _fail(f"{path}의 형식을 알 수 없어 건드리지 않았습니다.")
    backup = path.with_name(path.name + ".vibelog-backup")
    if not backup.exists():
        shutil.copy2(path, backup)
    return data


def worker_command() -> str:
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    target = str(pythonw if pythonw.exists() else exe)  # 작업 스케줄러에는 Windows 구분자 그대로
    if " " in target:
        target = f'"{target}"'
    return f"{target} -m vibelog.ingest"


def _is_ours(hook: dict) -> bool:
    return "vibelog/hook.py" in str(hook.get("command", "")).replace("\\", "/")


def _strip_ours(hooks: dict) -> dict:
    """VibeLog 항목만 지우고, 비게 된 그룹·이벤트는 정리한다. 다른 Hook은 그대로 둔다."""
    cleaned = {}
    for event, groups in hooks.items():
        kept = []
        for group in groups:
            inner = [h for h in group.get("hooks", []) if not _is_ours(h)]
            if inner:
                kept.append({**group, "hooks": inner})
        if kept:
            cleaned[event] = kept
    return cleaned


def _write_json_atomic(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def task_xml(command: str) -> str:
    """워커 작업 정의. `schtasks /SC MINUTE`로 만들면 배터리에서 멈추고 놓친 실행을 건너뛰어서 XML로 등록한다.

    - 배터리 설정 끔: 노트북을 뽑아도 수집이 처리된다.
    - StartWhenAvailable: 재부팅·절전으로 놓친 실행을 바로 따라잡는다.
    - ExecutionTimeLimit: 멈춘 워커가 IgnoreNew 때문에 다음 실행을 기본값 72시간 동안 막지 않게 한다.
    - InteractiveToken: 내 로그온 세션에서 돌며 관리자 권한이 필요 없다 (PRD 4장).
    """
    exe, _, args = command.partition(" -m ")
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{datetime.now():%Y-%m-%dT%H:%M:00}</StartBoundary>
      <Repetition><Interval>PT1M</Interval></Repetition>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(exe.strip('"'))}</Command>
      <Arguments>-m {escape(args)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def scheduler_install(command: str) -> bool:
    """1분마다 워커(ingest 1회)를 실행하는 작업을 등록하고 지금 한 번 시작한다.
    ONLOGON 트리거는 관리자 권한이 필요해서 쓰지 않는다 (PRD 4장)."""
    definition = db.home() / "tmp" / "task.xml"
    definition.parent.mkdir(parents=True, exist_ok=True)
    definition.write_text(task_xml(command), encoding="utf-16")
    try:
        created = subprocess.run(
            ["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(definition), "/F"],
            shell=False, capture_output=True, text=True, errors="replace",
        )
    finally:
        definition.unlink(missing_ok=True)
    if created.returncode != 0:
        typer.echo(f"[!!] 작업 스케줄러 등록 실패: {(created.stderr or created.stdout).strip()}", err=True)
        return False
    subprocess.run(["schtasks", "/Run", "/TN", TASK_NAME], shell=False, capture_output=True)
    return True


def scheduler_remove() -> bool:
    subprocess.run(["schtasks", "/End", "/TN", TASK_NAME], shell=False, capture_output=True)
    removed = subprocess.run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], shell=False, capture_output=True)
    return removed.returncode == 0


def scheduler_status() -> str | None:
    """작업 상태 문자열(Ready, Running 등). 등록 안 됐으면 None."""
    try:
        # schtasks 출력 인코딩이 콘솔 코드 페이지와 다를 수 있어 디코딩 오류는 무시한다
        out = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "CSV", "/NH"],
                             shell=False, capture_output=True, text=True, errors="replace")
    except OSError:
        return None
    lines = (out.stdout or "").strip().splitlines()
    if out.returncode != 0 or not lines:
        return None
    return lines[-1].rsplit(",", 1)[-1].strip().strip('"') or "?"


def _read_hooks_file(path: Path) -> dict:
    """Hook 설정 JSON을 읽는다. 처음 건드릴 때 백업을 남긴다. 형식이 이상하면 아무것도 쓰지 않고 멈춘다."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except json.JSONDecodeError as e:
        _fail(f"{path}가 올바른 JSON이 아니라서 건드리지 않았습니다: {e}")
    if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
        _fail(f"{path}의 형식을 알 수 없어 건드리지 않았습니다.")
    backup = path.with_name(path.name + ".vibelog-backup")
    if not backup.exists():
        shutil.copy2(path, backup)
    return data


def _write_hooks_file(path: Path, data: dict, groups: dict[str, dict]) -> None:
    """VibeLog 항목을 지우고 groups(이벤트 → Hook 그룹)를 붙인다. 다른 Hook은 그대로 둔다."""
    hooks = _strip_ours(data.get("hooks", {}))
    for event, group in groups.items():
        hooks.setdefault(event, []).append(group)
    if hooks:
        data["hooks"] = hooks
    else:
        data.pop("hooks", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(path, data)


@app.command("install-hooks")
def install_hooks(uninstall: bool = typer.Option(False, "--uninstall", help="VibeLog Hook과 워커 작업을 제거")) -> None:
    """Claude Code Hook(~/.claude/settings.json), Codex Hook(~/.codex/hooks.json, Codex가 있을 때),
    Antigravity Hook(~/.gemini/config/hooks.json, agy가 있을 때)과 워커(작업 스케줄러)를 등록한다."""
    path = claude_settings_path()
    codex_path = codex_hooks_path()
    with_codex = codex_path.parent.is_dir()  # Codex를 안 쓰는 PC에는 폴더를 만들지 않는다
    agy_path = agy_hooks_path()
    with_agy = agy_installed()
    data = _read_hooks_file(path)
    codex_data = _read_hooks_file(codex_path) if with_codex else {}  # 모두 읽은 뒤에 쓴다 (한쪽만 바뀌지 않게)
    agy_data = _read_agy_hooks(agy_path) if with_agy else {}

    try:
        agy_command = agy_hook_command() if with_agy and not uninstall else ""
    except ValueError as e:
        _fail(f"{e}\nVibeLog 폴더를 공백이 없는 경로로 옮긴 뒤 다시 실행하세요. 아무것도 바꾸지 않았습니다.")

    command = hook_command()
    groups: dict[str, dict] = {}
    if not uninstall:
        for event in HOOK_EVENTS:
            group: dict = {"hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}]}
            groups[event] = {"matcher": "*", **group} if event in TOOL_EVENTS else group
    _write_hooks_file(path, data, groups)

    codex_command = codex_hook_command()
    if with_codex:
        _write_hooks_file(codex_path, codex_data, {} if uninstall else {
            event: {"hooks": [{"type": "command", "command": codex_command,
                               "timeout": CODEX_TIMEOUTS.get(event, HOOK_TIMEOUT)}]}
            for event in CODEX_HOOK_EVENTS})

    if with_agy and not (uninstall and not agy_path.exists()):
        agy_data.pop(AGY_HOOK_NAME, None)  # 다른 이름의 Hook(herdr 등)은 그대로 둔다
        if not uninstall:
            agy_data[AGY_HOOK_NAME] = _agy_spec(agy_command)
        agy_path.parent.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(agy_path, agy_data)

    if uninstall:
        scheduler_remove()
        removed = [str(path)] + ([str(codex_path)] if with_codex else []) + ([str(agy_path)] if with_agy else [])
        typer.echo(f"VibeLog Hook과 워커 작업을 제거했습니다: {', '.join(removed)}")
        return
    typer.echo(f"Hook 등록: {path} ({', '.join(HOOK_EVENTS)})")
    typer.echo(f"  명령: {command}")
    if with_codex:
        typer.echo(f"Codex Hook 등록: {codex_path} ({', '.join(CODEX_HOOK_EVENTS)})")
        typer.echo(f"  명령: {codex_command}")
    if with_agy:
        typer.echo(f"Antigravity Hook 등록: {agy_path} ({', '.join(AGY_HOOK_EVENTS)})")
        typer.echo(f"  명령: {agy_command}")
    if scheduler_install(worker_command()):
        typer.echo(f"워커 등록: 작업 스케줄러 '{TASK_NAME}' (1분마다 스풀 처리, 지금 한 번 실행함)")
    else:
        typer.echo("워커 없이도 이벤트는 스풀에 쌓입니다. `python -m vibelog.ingest`로 수동 처리할 수 있습니다.")
    typer.echo("실행 중인 Claude Code 세션은 다시 시작해야 Hook이 적용됩니다.")
    if with_codex:
        typer.echo("Codex는 다음에 열 때 Hook 신뢰(review hooks / trust all)를 승인해야 Hook이 실행됩니다.")
    if with_agy:
        typer.echo("실행 중인 agy 세션은 다시 시작해야 Hook이 적용됩니다.")


# ---------- doctor ----------

def _last_error(path: Path) -> str | None:
    """로그의 마지막 항목: 타임스탬프와 마지막 줄(예외 메시지)."""
    if not path.is_file():
        return None
    lines = [l for l in path.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
    if not lines:
        return None
    stamp = next((l for l in reversed(lines) if l[:4].isdigit() and "T" in l[:20]), "")
    return f"{stamp[:19]} {lines[-1].strip()}"


def _dir_files(directory: Path, pattern: str = "*.json") -> list[Path]:
    return sorted(directory.glob(pattern)) if directory.is_dir() else []


@app.command()
def doctor() -> None:
    """Hook·워커·스풀·오류·프로젝트 상태를 한 번에 보여준다."""
    ok, bad = "[OK]", "[!!]"
    home = db.home()

    # Hook
    path = claude_settings_path()
    installed, commands, agy_files = 0, set(), set()
    try:
        hooks = json.loads(path.read_text(encoding="utf-8")).get("hooks", {}) if path.exists() else {}
        for event in HOOK_EVENTS:
            mine = [h.get("command") for g in hooks.get(event, []) for h in g.get("hooks", []) if _is_ours(h)]
            installed += bool(mine)
            commands.update(mine)
    except (json.JSONDecodeError, AttributeError, OSError):
        typer.echo(f"{bad} {path}를 읽을 수 없습니다")
    typer.echo(f"{ok if installed == len(HOOK_EVENTS) else bad} Hook {installed}/{len(HOOK_EVENTS)} 이벤트 등록 ({path})")
    codex_path = codex_hooks_path()
    if codex_path.parent.is_dir():
        codex_installed = 0
        try:
            codex_hooks = json.loads(codex_path.read_text(encoding="utf-8")).get("hooks", {}) if codex_path.exists() else {}
            for event in CODEX_HOOK_EVENTS:
                mine = [h.get("command") for g in codex_hooks.get(event, []) for h in g.get("hooks", []) if _is_ours(h)]
                codex_installed += bool(mine)
                commands.update(c.removeprefix("& ") for c in mine if c)
        except (json.JSONDecodeError, AttributeError, OSError):
            typer.echo(f"{bad} {codex_path}를 읽을 수 없습니다")
        mark = ok if codex_installed == len(CODEX_HOOK_EVENTS) else bad
        typer.echo(f"{mark} Codex Hook {codex_installed}/{len(CODEX_HOOK_EVENTS)} 이벤트 등록 ({codex_path})")
    if agy_installed():
        agy_path = agy_hooks_path()
        agy_count = 0
        try:
            spec = json.loads(agy_path.read_text(encoding="utf-8")).get(AGY_HOOK_NAME, {}) if agy_path.exists() else {}
            for event in AGY_HOOK_EVENTS:
                # 따옴표가 든 예전 명령은 agy에서 실행되지 않으므로 등록으로 치지 않는다
                mine = [h["command"] for h in _agy_handlers(spec, event) if _is_ours(h) and '"' not in h["command"]]
                agy_count += bool(mine)
                agy_files.update(tuple(_agy_command_files(c)) for c in mine)
        except (json.JSONDecodeError, AttributeError, OSError):
            typer.echo(f"{bad} {agy_path}를 읽을 수 없습니다")
        mark = ok if agy_count == len(AGY_HOOK_EVENTS) else bad
        hint = "" if mark == ok else " (`vibelog install-hooks`를 다시 실행하세요)"
        typer.echo(f"{mark} Antigravity Hook {agy_count}/{len(AGY_HOOK_EVENTS)} 이벤트 등록 ({agy_path}){hint}")
    # 어떤 Python으로 등록됐든(저장소 .venv, uv tool) 실행 파일과 hook.py가 실제로 있으면 된다
    for files in sorted({tuple(shlex.split(c)[:2]) for c in commands if c} | agy_files):
        missing = [p for p in files if not Path(p).is_file()]
        if missing:
            typer.echo(f"{bad} Hook 명령의 파일이 없습니다: {', '.join(missing)} "
                       f"(`vibelog install-hooks`를 다시 실행하세요)")

    # 워커
    status = scheduler_status()
    typer.echo(f"{ok if status else bad} 워커 작업 '{TASK_NAME}': {status or '등록 안 됨'}")

    # 스풀: 워커는 1분마다 비우므로 3분 넘게 남은 파일이 있으면 워커가 멈춘 것
    pending = sorted(_dir_files(home / "spool" / "claude") + _dir_files(home / "spool" / "codex")
                     + _dir_files(home / "spool" / "agy"),
                     key=lambda p: p.stat().st_mtime)
    age = (time.time() - pending[0].stat().st_mtime) if pending else 0
    oldest = f", 가장 오래된 것 {age / 60:.0f}분 전" if pending else ""
    typer.echo(f"{bad if age > 180 else ok} 스풀 대기: {len(pending)}건{oldest}")
    failed = list((home / "spool" / "_failed").rglob("*.json")) if (home / "spool" / "_failed").is_dir() else []
    if failed:
        typer.echo(f"{bad} 처리 실패한 스풀 파일 {len(failed)}건: {home / 'spool' / '_failed'}")

    # 오류
    for label, log in (("Hook", home / "spool" / "_errors.log"), ("ingest", home / "logs" / "ingest.log")):
        last = _last_error(log)
        typer.echo(f"{bad if last else ok} 마지막 {label} 오류: {last or '없음'}")

    # 프로젝트·DB
    with db.open_db() as conn:
        projects = conn.execute("SELECT * FROM projects ORDER BY name").fetchall()
        typer.echo(f"{ok if projects else bad} 등록 프로젝트 {len(projects)}개")
        for p in projects:
            state = "수집" if p["capture_enabled"] else "일시정지"
            if not p["snapshot_enabled"]:
                state += ", 스냅샷 꺼짐: tool_input만 근거"
            missing = "" if Path(p["root_path"]).exists() else "  ← 폴더 없음 (옮겼다면 vibelog add <새 경로>)"
            typer.echo(f"     {p['name']} [{state}] {p['root_path']}{missing}")
        s, t, e, f, last = conn.execute(
            "SELECT (SELECT COUNT(*) FROM sessions), (SELECT COUNT(*) FROM turns),"
            " (SELECT COUNT(*) FROM events), (SELECT COUNT(*) FROM file_changes),"
            " (SELECT MAX(received_at) FROM events)").fetchone()
        typer.echo(f"{ok} DB: 세션 {s}, 턴 {t}, 이벤트 {e}, 파일 변경 {f}, 마지막 이벤트 {last or '-'}")
        # 턴 안에서 와야 할 이벤트(도구·Stop 등)가 턴에 못 붙었으면 턴 조립 규칙이 실제 입력과 어긋난 것
        orphans = conn.execute(
            "SELECT s.external_session_id, COUNT(*) AS n FROM events e JOIN sessions s ON s.id = e.session_id"
            " WHERE e.turn_id IS NULL AND e.event_name NOT IN ('SessionStart', 'SessionEnd')"
            " GROUP BY s.id ORDER BY MAX(e.id) DESC").fetchall()
        total = sum(r["n"] for r in orphans)
        typer.echo(f"{bad if total else ok} 턴에 연결되지 않은 이벤트: {total}건")
        for r in orphans[:3]:
            typer.echo(f"     세션 {r['external_session_id'][:8]}: {r['n']}건")

    # Notion
    from vibelog import notion

    for healthy, line in notion.health():
        typer.echo(f"{ok if healthy else bad} {line}")

    # 최근 7일 안에 이벤트를 버린 미등록 폴더 (PRD 8장)
    recent = []
    for f in _dir_files(home / "spool" / "_dropped"):
        if time.time() - f.stat().st_mtime < 7 * 86400:
            try:
                recent.append(json.loads(f.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
    if recent:
        typer.echo(f"{bad} 최근 이벤트가 버려진 미등록 폴더 {len(recent)}개 (수집하려면 vibelog add <경로>):")
        for r in sorted(recent, key=lambda r: r["last_seen"], reverse=True):
            typer.echo(f"     {r['cwd']} (마지막 {r['last_seen']})")
