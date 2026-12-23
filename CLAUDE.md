# VibeLog

Claude Code·Codex CLI 작업을 Hook으로 수집해, 실제 코드 변경을 근거로 한 개발 기록을 Notion에 만드는 개인용 도구.
1인 개발, Windows 11 전용. 전체 요구사항은 `docs/PRD.md`가 기준이다. 이 파일과 PRD가 충돌하면 PRD를 따르고, 나에게 알려라.

## 현재 단계

- 진행 중: 없음 (다음 단계는 사용자와 정한다). 실사용 관찰(PRD 14장 2주 확인)은 2026-11-16 사용자 판단으로 완료, 이후 관찰은 단계 진행과 함께 한다
- 완료: P1 거절된 출력의 재시도 (2026-12-23, PRD v1.14. 12/18에 실제로 깨진 출력을 Sonnet 5.6에 보내 내용이 그대로인 JSON으로 고쳐지는 것을 확인, 그 출력으로 orbit v2 노트를 복구)
- 완료: P1 노트 생성 사용량 기록 (2026-12-16, PRD v1.13. 실사용 orbit 세션 999553e1(112턴, 자료 457KB)을 다시 만들어 `usage.json`에 입력 319,876·출력 7,602토큰이 남는 것을 확인)
- 완료: P1 노트 뒤에 늘어난 턴 표시 (2026-12-10, PRD v1.12. 실사용에서 노트를 만든 세션을 이어 작업하자 `vibelog sessions`에 `+1`이 나오고, `vibelog note --session`으로 다시 만들자 사라지는 것을 사용자가 확인)
- 완료: P1 Antigravity CLI(agy) 수집 (2026-12-03, PRD v1.11. 실사용 agy 세션이 수집·노트 생성까지 동작하는 것을 사용자가 확인)
- 완료: sessions 마지막 활동 정렬·Notion 제목 반영 (2026-12-01, PRD v1.9. 실사용에서 이어서 작업한 orbit 세션이 오늘 날짜로 맨 위에 나오고, Notion에서 고친 제목이 `vibelog sync`로 반영되는 것을 확인)
- 완료: P1 주간 회고 `vibelog week` (2026-11-16, PRD v1.7, 보관 처리는 v1.8. 실사용 DB에서 `vibelog sync`가 Notion의 Archived를 반영하고 `vibelog week`의 정리할 Draft가 6개에서 5개로 줄어든 것을 확인, 완료는 사용자 판단)
- 완료: P1 트러블슈팅 검색 `vibelog search` (2026-11-16, PRD v1.6. 실사용 DB에서 Playwright 오류 문구로 pixel-spike 항목을 찾음, 명령 출력의 ANSI 색상 코드 제거)
- 완료: P1 Troubleshooting DB (2026-11-16, PRD v1.5. 실사용 세션 eac3e06d의 실패 명령 3개가 Troubleshooting 페이지 2개(해결)로 게시됨, 같은 원인 실패는 한 항목으로 묶임)
- 완료: Codex apply\_patch 근거 (2026-11-09, PRD v1.4: apply\_patch 변경은 Observed, 셸 명령 변경은 Correlated)
- 완료: P1 Codex 수집 (2026-11-09, 실사용 Codex 세션 01a1becb가 "도구 Codex · 근거 수준 Correlated" 노트로 게시됨, 종료 코드는 transcript에서 읽음)
- 완료: M5 안정화 (2026-11-09, 12장 자동 테스트 전체 통과, 오프라인 수집·재부팅 복구 수동 확인. 1주일 무개입 기준은 3일 관찰 후 사용자 판단으로 완료)
- 완료: M4 Notion (2026-11-06, 실제 Notion에서 노트 4개 게시→승인 한 바퀴, 중복 페이지 0 확인)
- 완료: M3 노트 생성 (2026-11-06, PRD v1.2 개발 기록 형식. 실사용 세션 노트 3개를 읽고 맥락 파악 확인)
- 완료: M2 Git 스냅샷 (2026-11-05, 실사용 리포 2개에서 턴 diff 기록·`git status` 무오염 확인)
- 완료: M1 Claude 수집 (2026-11-05, 실사용 DB에서 턴 조립·중복 0건 확인)
- 완료: M0 착수 전 확인 (2026-11-04, fixture는 `tests/fixtures/claude/`, `tests/fixtures/codex/`)
- 한 번에 한 단계만 구현한다. 다음 단계 기능을 미리 만들지 않는다. 단계가 끝나면 이 섹션을 갱신하자고 제안한다.

## 기술 스택 (변경 금지)

- Python 3.12+, 패키지 관리 `uv`, 설치 `uv tool install -e .`
- 의존성은 typer, pydantic, httpx, keyring, python-ulid, pytest만. 그 외 라이브러리가 필요하면 먼저 묻는다.
- DB는 표준 라이브러리 `sqlite3`. ORM·Alembic 쓰지 않음. 마이그레이션은 `migrations/NNN_*.sql` + `PRAGMA user_version`.
- 데스크톱 UI, 웹 서버, 트레이 앱은 MVP 범위가 아니다. 만들지 않는다.
- 저장소 구조는 PRD 13장을 따른다.

## 절대 규칙

### hook.py
- 표준 라이브러리만 import한다 (시작 속도).
- 어떤 예외가 나도 `exit 0`. stdout에는 아무것도 쓰지 않는다. 오류는 `spool/_errors.log`에만 남긴다.
- DB 접근, 네트워크 요청, LLM 호출을 하지 않는다. 마스킹 후 스풀에 원자적으로 쓰고(임시 파일 → rename) 끝낸다.
- 환경 변수 `VIBELOG_DISABLE=1`이면 즉시 `exit 0`.
- 등록되지 않았거나 일시정지된 프로젝트의 이벤트는 버린다.
- 목표 실행 시간 300ms 이내.

### Git
- 사용자의 `.git/index`, 브랜치, 작업 트리를 절대 바꾸지 않는다.
- 스냅샷은 임시 `GIT_INDEX_FILE` + `git read-tree HEAD` + `git add -A` + `git write-tree`로만 한다 (PRD 6장).
- `git commit`, `git stash`, 실제 인덱스에 대한 `git add`, `git checkout`, `git reset`을 코드에서 호출하지 않는다.
- git 호출은 `subprocess.run([...], shell=False)`에 리스트 인자로 한다.

### 데이터·보안
- 로컬 SQLite가 원본, Notion은 파생본.
- 외부 전송(`claude -p`, Notion)은 사용자가 `vibelog note` / `vibelog sync`를 실행할 때만 일어난다. 워커는 외부로 아무것도 보내지 않는다.
- `.env`, 키 파일, 제외 경로(PRD 10장)의 내용은 스풀·DB·프롬프트·Notion 어디에도 들어가면 안 된다.
- 토큰은 `keyring`에만 저장. 코드, 설정 파일, DB, 로그에 평문으로 쓰지 않는다.

### 노트 생성
- AI가 쓴 주장에 근거 ID가 없으면 "추론"으로 표시한다. 테스트 로그가 없으면 검증은 "미실행"이다. 검증 성공을 지어내지 않는다.
- `claude -p`는 `VIBELOG_DISABLE=1` 환경에서, 읽기 전용 도구(`Read,Grep,Glob`)만 허용해 실행한다.

## Windows 주의

- 경로는 `pathlib.Path`로 다루고, DB에는 프로젝트 루트 기준 상대 경로를 `/` 구분자로 저장한다.
- 데이터 위치는 `%LOCALAPPDATA%\VibeLog\` (`os.environ["LOCALAPPDATA"]`).
- 파일은 항상 `encoding="utf-8"`로 읽고 쓴다. stdin도 바이트로 읽어 UTF-8로 디코딩한다.
- Hook 명령에는 Python 실행 파일의 절대 경로를 쓴다.

## 작업 방식

1. 기능을 만들기 전에 해당 단계의 인수 테스트(PRD 12장)를 pytest로 먼저 작성한다.
2. 테스트 입력은 `tests/fixtures/`의 실제 Hook 샘플을 쓴다. 샘플이 없으면 만들어내지 말고 나에게 요청한다.
3. 구현 후 `uv run pytest`가 모두 통과해야 완료다.
4. 완료 보고에는 바뀐 파일, 통과한 테스트, 내가 직접 확인해야 할 것(수동 테스트)을 짧게 적는다.
5. PRD에 없는 결정을 해야 하면 가장 단순한 쪽을 고르고, 그 결정을 보고에 적는다.
6. 범위를 넘는 개선 아이디어는 구현하지 말고 보고 끝에 한 줄로 제안만 한다.

## 명령어

```
uv sync                  # 의존성 설치
uv run pytest            # 테스트
uv run vibelog doctor    # 상태 확인
```
