"""vibelog 명령 (typer). M1: add, pause, resume, install-hooks, doctor. M2: doctor에 스냅샷 상태. M3: note, sessions.
M4: notion-setup, sync, doctor에 Notion 상태."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sqlite3
import sys
import time
from pathlib import Path
from typing import Optional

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
        report = note_mod.run(session=session, commit=commit, since=since, progress=typer.echo, force=force)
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
    if not (report.published or report.trashed or report.pulled or report.failed):
        typer.echo("동기화할 것이 없습니다.")


@app.command()
def sessions(limit: int = typer.Option(15, "--limit", help="보여줄 세션 수")) -> None:
    """최근 세션을 보여준다. 맨 앞 8자리를 `vibelog note --session`에 쓴다."""
    from vibelog import note as note_mod

    with db.open_db() as conn:
        rows = note_mod.list_sessions(conn, limit)
    if not rows:
        typer.echo("수집된 세션이 없습니다.")
    for r in rows:
        state = "진행" if r["status"] == "active" else "종료"
        typer.echo(f"{r['id']}  {r['project']:<12} {state}  {r['started']}  턴 {r['turns']:<3} 변경 {r['changes']:<3} "
                   f"노트 {r['note']:<7} {r['question']}")


# ---------- install-hooks ----------

HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure", "Stop", "SessionEnd")
TOOL_EVENTS = ("PostToolUse", "PostToolUseFailure")  # matcher가 필요한 이벤트
HOOK_TIMEOUT = 5  # 초 (PRD 5장)
TASK_NAME = "VibeLogIngest"


def claude_settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def hook_script() -> Path:
    from vibelog import hook

    return Path(hook.__file__).resolve()


def _arg(path: Path) -> str:
    """bash·cmd·PowerShell 어디서든 통하도록 / 구분자, 공백이 있을 때만 따옴표."""
    s = Path(path).as_posix()
    return f'"{s}"' if " " in s else s


def hook_command() -> str:
    return f"{_arg(Path(sys.executable))} {_arg(hook_script())} --provider claude"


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


def scheduler_install(command: str) -> bool:
    """1분마다 워커(ingest 1회)를 실행하는 작업을 등록하고 지금 한 번 시작한다.
    ONLOGON 트리거는 관리자 권한이 필요해서 쓰지 않는다 (PRD 4장)."""
    created = subprocess.run(
        ["schtasks", "/Create", "/TN", TASK_NAME, "/SC", "MINUTE", "/MO", "1", "/F", "/TR", command],
        shell=False, capture_output=True, text=True,
    )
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
        out = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "CSV", "/NH"],
                             shell=False, capture_output=True, text=True)
    except OSError:
        return None
    lines = out.stdout.strip().splitlines()
    if out.returncode != 0 or not lines:
        return None
    return lines[-1].rsplit(",", 1)[-1].strip().strip('"') or "?"


@app.command("install-hooks")
def install_hooks(uninstall: bool = typer.Option(False, "--uninstall", help="VibeLog Hook과 워커 작업을 제거")) -> None:
    """Claude Code Hook(~/.claude/settings.json)과 워커(작업 스케줄러)를 등록한다."""
    path = claude_settings_path()
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError as e:
            _fail(f"{path}가 올바른 JSON이 아니라서 건드리지 않았습니다: {e}")
        if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
            _fail(f"{path}의 형식을 알 수 없어 건드리지 않았습니다.")
        backup = path.with_name("settings.json.vibelog-backup")
        if not backup.exists():
            shutil.copy2(path, backup)

    hooks = _strip_ours(data.get("hooks", {}))
    command = hook_command()
    if not uninstall:
        for event in HOOK_EVENTS:
            group: dict = {"hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT}]}
            if event in TOOL_EVENTS:
                group = {"matcher": "*", **group}
            hooks.setdefault(event, []).append(group)
    if hooks:
        data["hooks"] = hooks
    else:
        data.pop("hooks", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(path, data)

    if uninstall:
        scheduler_remove()
        typer.echo(f"VibeLog Hook과 워커 작업을 제거했습니다: {path}")
        return
    typer.echo(f"Hook 등록: {path} ({', '.join(HOOK_EVENTS)})")
    typer.echo(f"  명령: {command}")
    if scheduler_install(worker_command()):
        typer.echo(f"워커 등록: 작업 스케줄러 '{TASK_NAME}' (1분마다 스풀 처리, 지금 한 번 실행함)")
    else:
        typer.echo("워커 없이도 이벤트는 스풀에 쌓입니다. `python -m vibelog.ingest`로 수동 처리할 수 있습니다.")
    typer.echo("실행 중인 Claude Code 세션은 다시 시작해야 Hook이 적용됩니다.")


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
    installed, commands = 0, set()
    try:
        hooks = json.loads(path.read_text(encoding="utf-8")).get("hooks", {}) if path.exists() else {}
        for event in HOOK_EVENTS:
            mine = [h.get("command") for g in hooks.get(event, []) for h in g.get("hooks", []) if _is_ours(h)]
            installed += bool(mine)
            commands.update(mine)
    except (json.JSONDecodeError, AttributeError, OSError):
        typer.echo(f"{bad} {path}를 읽을 수 없습니다")
    typer.echo(f"{ok if installed == len(HOOK_EVENTS) else bad} Hook {installed}/{len(HOOK_EVENTS)} 이벤트 등록 ({path})")
    # 어떤 Python으로 등록됐든(저장소 .venv, uv tool) 실행 파일과 hook.py가 실제로 있으면 된다
    for command in sorted(c for c in commands if c):
        missing = [p for p in shlex.split(command)[:2] if not Path(p).is_file()]
        if missing:
            typer.echo(f"{bad} Hook 명령의 파일이 없습니다: {', '.join(missing)} "
                       f"(`vibelog install-hooks`를 다시 실행하세요)")

    # 워커
    status = scheduler_status()
    typer.echo(f"{ok if status else bad} 워커 작업 '{TASK_NAME}': {status or '등록 안 됨'}")

    # 스풀: 워커는 1분마다 비우므로 3분 넘게 남은 파일이 있으면 워커가 멈춘 것
    pending = _dir_files(home / "spool" / "claude")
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
