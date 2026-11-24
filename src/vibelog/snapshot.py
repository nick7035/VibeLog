"""Git 스냅샷: 임시 인덱스 + write-tree, 트리 비교 (PRD 6장).

hook.py가 직접 import하므로 표준 라이브러리만 쓴다.

사용자의 .git/index·브랜치·작업 트리는 건드리지 않는다. 인덱스를 쓰는 git 호출은 모두
GIT_INDEX_FILE을 VibeLog tmp 아래 파일로 둔다. git이 쓰는 것은 그 임시 인덱스와 .git/objects의 새 객체뿐이다.

속도: `read-tree HEAD`로 만든 인덱스에는 stat 정보가 없어 `add -A`가 모든 파일을 다시 해시한다
(파일 500개에 ~240ms, 2026-11-05 측정. Hook 목표 300ms를 넘는다). 그래서 프로젝트마다 마지막 임시 인덱스를
`tmp/idx-cache-<project_id>`로 남겨 두고, 다음 스냅샷은 그 사본에서 `add -A`만 한다 (~80ms).
캐시가 없거나 실패한 뒤에만 `read-tree HEAD`로 새로 만든다 (cold 실행, 결과에 "cold": true).

cold 실행은 리포 크기에 비례해 느리다 (sample-game 파일 1,688개: cold 2.3초, warm 0.1초. 2026-11-05 측정).
그래서 cold 결과는 "큰 리포" 판정(SLOW_MS)에 쓰지 않고, 캐시는 워커가 시간 제한을 넉넉히 두고 미리 만든다(ingest.warm_caches).
"""

import os
import re
import shutil
import subprocess
import time

SNAPSHOT_EVENTS = ("UserPromptSubmit", "Stop")
BUDGET_S = 3.0      # Hook timeout 5초 안에서 스냅샷에 쓰는 최대 시간
WARM_BUDGET_S = 120.0  # 워커가 캐시를 미리 만들 때의 최대 시간
SLOW_MS = 2000      # warm 스냅샷이 이보다 느리면 ingest가 그 프로젝트의 스냅샷을 끈다 (PRD 6장 "큰 리포")


class SnapshotError(RuntimeError):
    pass


def in_git_repo(root):
    """root 또는 상위 폴더에 .git(폴더 또는 worktree용 파일)이 있으면 True. git을 띄우지 않는다."""
    path = os.path.abspath(root)
    while True:
        if os.path.exists(os.path.join(path, ".git")):
            return True
        parent = os.path.dirname(path)
        if parent == path:
            return False
        path = parent


def _git(args, cwd, env=None, timeout=None):
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, shell=False, capture_output=True,
        stdin=subprocess.DEVNULL, timeout=timeout,
    )


def _remove(*paths):
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            pass


def cache_path(tmp_dir, cache_key):
    return os.path.join(tmp_dir, f"idx-cache-{cache_key}")


def take(root, tmp_dir, cache_key, name, budget=BUDGET_S):
    """root의 작업 트리 전체(미추적 포함, .gitignore 존중)를 트리 객체로 저장한다.

    돌려주는 값: {"tree": "<sha>", "ms": n} 또는 {"skipped": "not_git"} / {"skipped": "timeout", "ms": n}.
    캐시 없이 새로 만든 실행이면 "cold": True가 붙는다. git 오류는 SnapshotError로 올린다.
    """
    if not in_git_repo(root):
        return {"skipped": "not_git"}
    start = time.perf_counter()

    def left():
        return max(0.1, budget - (time.perf_counter() - start))

    def elapsed():
        return round((time.perf_counter() - start) * 1000)

    os.makedirs(tmp_dir, exist_ok=True)
    cache = cache_path(tmp_dir, cache_key)
    idx = os.path.join(tmp_dir, f"idx-{name}")
    env = dict(os.environ, GIT_INDEX_FILE=idx)
    ok = False
    cold = {}
    try:
        try:
            # copy2: 캐시의 수정 시각을 그대로 둔다. 복사본 시각이 '지금'이 되면 git racy-index 검사가 꺼져
            # 캐시를 만든 시각과 같은 시각에 같은 크기로 바뀐 파일을 변경 없음으로 본다.
            shutil.copy2(cache, idx)
        except FileNotFoundError:
            cold = {"cold": True}
            # 커밋이 없는 리포면 read-tree가 실패한다 → 빈 인덱스에서 시작한다
            if _git(["read-tree", "HEAD"], root, env, left()).returncode != 0:
                _remove(idx)
        for args in (["add", "-A"], ["write-tree"]):
            result = _git(args, root, env, left())
            if result.returncode != 0:
                message = result.stderr.decode("utf-8", "replace").strip()
                raise SnapshotError(f"git {' '.join(args)} 실패 ({result.returncode}): {message[:500]}")
        tree = result.stdout.decode("ascii").strip()
        os.replace(idx, cache)
        ok = True
        return {"tree": tree, "ms": elapsed(), **cold}
    except subprocess.TimeoutExpired:
        return {"skipped": "timeout", "ms": elapsed(), **cold}
    finally:
        _remove(idx, idx + ".lock")
        if not ok:
            _remove(cache)  # 캐시가 원인일 수 있으니 다음에는 read-tree부터 새로 만든다


# ---------- 트리 비교 (ingest용) ----------

_STATUS = {"A": "added", "M": "modified", "D": "deleted", "T": "modified"}
_DIFF_OPTS = ["-c", "core.quotepath=false", "diff", "--no-color", "--no-ext-diff", "--no-textconv",
              "--no-renames", "--relative"]
_HEADER = re.compile(r"(?m)^(?=diff --git )")


def diff(root, before, after, timeout=120):
    """두 트리의 파일별 변경: [(change_type, 상대 경로, patch)]. root가 리포 하위 폴더면 그 아래만 본다."""
    if before == after:
        return []
    names = _git([*_DIFF_OPTS, "--name-status", "-z", before, after], root, timeout=timeout)
    if names.returncode != 0:
        raise SnapshotError(f"git diff 실패: {names.stderr.decode('utf-8', 'replace').strip()[:500]}")
    parts = names.stdout.decode("utf-8", "replace").split("\0")
    entries = [(_STATUS.get(parts[i][:1], "modified"), parts[i + 1]) for i in range(0, len(parts) - 1, 2)]
    if not entries:
        return []

    full = _git([*_DIFF_OPTS, "--patch", before, after], root, timeout=timeout)
    chunks = [c for c in _HEADER.split(full.stdout.decode("utf-8", "replace")) if c]
    if full.returncode == 0 and len(chunks) == len(entries):
        return [(kind, path, chunk) for (kind, path), chunk in zip(entries, chunks)]

    # 순서가 맞지 않으면 파일마다 따로 뽑는다
    out = []
    for kind, path in entries:
        one = _git([*_DIFF_OPTS, "--patch", before, after, "--", f":(literal){path}"], root, timeout=timeout)
        out.append((kind, path, one.stdout.decode("utf-8", "replace")))
    return out
