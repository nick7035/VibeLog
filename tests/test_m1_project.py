"""M1 인수 테스트: `vibelog add`와 프로젝트 식별 (PRD 8장, 12장)."""

from __future__ import annotations

import shutil

from conftest import cli, db, git, load_fixture, make_repo, run_hook, same_path, spool_files

UPS = "UserPromptSubmit_none_20261104T161231_446069.json"


# PRD 12: 프로젝트 폴더를 옮긴 뒤 `vibelog add`하면 기존 프로젝트에 연결되고,
#         이전 노트의 Notion 페이지가 중복 생성되지 않는다.
# M1은 "기존 프로젝트에 연결"(같은 project id 유지)까지만 확인한다. Notion 쪽은 M4.

def test_moved_folder_links_to_existing_project(home, tmp_path):
    old = make_repo(tmp_path / "old")
    cli("add", str(old))
    with db(home) as conn:
        [before] = conn.execute("SELECT * FROM projects").fetchall()
    assert before["repo_fingerprint"] == git(old, "rev-list", "--max-parents=0", "HEAD")

    new = tmp_path / "new"
    shutil.move(old, new)
    result = cli("add", str(new), input="y\n")
    assert "기존 프로젝트 이동으로 연결할까요?" in result.output

    with db(home) as conn:
        rows = conn.execute("SELECT * FROM projects").fetchall()
    assert len(rows) == 1
    assert rows[0]["id"] == before["id"]
    assert same_path(rows[0]["root_path"], new)

    # 연결 후 새 경로의 이벤트는 수집된다
    run_hook(load_fixture(UPS, cwd=str(new)))
    assert len(spool_files(home)) == 1


def test_clone_with_existing_old_path_is_separate_project(home, tmp_path):
    origin = make_repo(tmp_path / "origin")
    cli("add", str(origin))
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))

    cli("add", str(clone))

    with db(home) as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY root_path").fetchall()
    assert len(rows) == 2
    assert rows[0]["repo_fingerprint"] == rows[1]["repo_fingerprint"]
    assert rows[0]["id"] != rows[1]["id"]
