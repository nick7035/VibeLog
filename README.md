# VibeLog

Claude Code·Codex CLI 작업을 Hook으로 수집해, **실제 코드 변경을 근거로 한 개발 기록**를 Notion에 만드는 개인용 도구.

> "내가 물어본 것 → AI가 바꾼 코드 → 결정과 이유 → 검증 여부 → 남은 일"을 한 노트로 잇는다.

- 1인 개발, 개인 사용 전용 (Windows 11, Python 3.12+, Claude Code 구독)
- 전체 요구사항: [`docs/PRD.md`](docs/PRD.md) (v1.8)
- 설치·사용 가이드: [`docs/GUIDE.md`](docs/GUIDE.md)
- 작업 규칙: [`CLAUDE.md`](CLAUDE.md)

## 현재 상태

**MVP(M0~M5)와 P1 Codex 수집 완료.** 2026-11-04부터 실제 프로젝트에서 수집을 켜 두고 있다.
노트는 로컬 Markdown(`%LOCALAPPDATA%\VibeLog\notes\`)으로 나오고, `vibelog notion-setup` 후에는 Notion에 Draft로 올라간다.

아래 "사용법"의 명령은 모두 동작한다. Codex CLI도 수집한다(`~/.codex`가 있으면 `install-hooks`가 함께 등록, Codex에서 Hook 신뢰 승인 필요).
실제 Hook 입력 fixture는 `tests/fixtures/claude/`, `tests/fixtures/codex/`에 있다.

| 단계 | 내용 | 상태 |
| --- | --- | --- |
| M0 | 실제 Hook 입력 fixture 수집, 14장 체크리스트 | 완료 (2026-11-04) |
| M1 | Claude 수집: `hook.py`, 스풀, ingest, DB, `install-hooks`, `add`, `pause`, `doctor` | 완료 (2026-11-05) |
| M2 | Git 스냅샷, diff 귀속, 사용자 수정 분리 | 완료 (2026-11-05) |
| M3 | 노트 생성 (`claude -p`, Pydantic 검사, 로컬 Markdown) | 완료 (2026-11-06) |
| M4 | Notion 게시·동기화 | 완료 (2026-11-06) |
| M5 | 안정화: 마스킹 강화, 중단·재부팅 복구, 보존 기간, `forget`·`export`·`move` | 완료 (2026-11-09) |
| P1 | Codex CLI 수집 (turn_id, transcript 종료 코드, apply_patch는 Observed·셸 변경은 Correlated) | 완료 (2026-11-09) |
| P1 | Antigravity CLI(agy) 수집 (edit_file·write_file은 Observed, 명령 변경은 Correlated) | 완료 (2026-12-03) |
| P1 | Troubleshooting: 실패한 명령 → 증상·원인·해결, Notion Troubleshooting DB | 완료 (2026-11-16) |
| P1 | 트러블슈팅 검색 `vibelog search` | 완료 (2026-11-16) |
| P1 | 주간 회고 `vibelog week`, 보관한 노트 반영 | 완료 (2026-11-16) |

## 동작 방식

```text
[자동 · 내 PC 안에서만]
CLI Hook → hook.py (마스킹·Git 스냅샷) → spool/*.json → ingest 워커 → SQLite

[수동 · 내가 명령할 때만 외부 전송]
SQLite → vibelog note (claude -p) → Notion Draft → 내가 승인(Published)
                         vibelog sync: 승인 상태를 DB에 반영
```

- **수집:** Hook은 표준 라이브러리만 쓰고, 어떤 오류에도 `exit 0`·stdout 무출력으로 CLI를 방해하지 않는다. 스풀에 원자적으로 쓰고 끝낸다.
- **Git 귀속:** 임시 `GIT_INDEX_FILE`로 턴 시작·끝의 트리를 `write-tree`해 비교한다. 사용자의 staging·브랜치·작업 트리는 건드리지 않는다.
- **노트:** 세션(또는 커밋) 단위. 근거 ID 없는 주장은 "추론", 테스트 로그가 없으면 검증은 "미실행"으로 표시한다.
- **Notion:** UI 역할. AI 영역(토글)만 갱신하고 "내 메모"와 Status는 덮어쓰지 않는다.

## 사용법

스마트 앱 컨트롤이 `vibelog.exe`를 막으면 `python -m vibelog <명령>`으로 실행한다.

```powershell
uv tool install -e .          # vibelog 명령 설치
vibelog install-hooks         # Claude Code·Codex·agy Hook + 워커(작업 스케줄러) 등록
vibelog add C:\path\to\repo   # 수집할 프로젝트 등록 (미등록 폴더는 수집 안 함)
vibelog doctor                # Hook·워커·스풀·오류·Notion 연결 상태

vibelog notion-setup <허브 URL> # 토큰 저장(자격 증명 관리자), 허브 아래 Projects·Dev Notes·Troubleshooting 생성
vibelog note                  # 오늘 끝난 세션마다 노트 1개 생성 → Notion Draft
vibelog note --session <id>   # 특정 세션
vibelog note --commit <sha>   # 커밋에 들어간 변경
vibelog note --since 2h       # 최근 2시간
vibelog sessions              # 최근 세션 한 줄씩 (둘째 칸 8자리를 --session에, *는 진행 중)
vibelog search <오류 메시지>   # 지난 트러블슈팅 항목의 원인·해결 (로컬 DB만, --project, --limit)
vibelog sync                  # 승인·보관(Archived, 휴지통) 상태 동기화, 밀린 게시 재시도
vibelog week [--last]         # 주간 회고: 승인 수(목표 3), Draft·노트 없는 세션·미해결 트러블슈팅 (로컬 DB만)

vibelog pause [프로젝트] / vibelog resume
vibelog forget --session <id> # DB·스풀에서 삭제, Notion 페이지는 휴지통
vibelog export                # JSON 내보내기
vibelog move <이전> <새>       # 폴더 이동 수동 연결
```

`VIBELOG_DISABLE=1` 환경 변수가 있으면 Hook은 아무것도 수집하지 않는다.
워커가 꺼져 있어도 이벤트는 스풀에 쌓이고, `vibelog note`·`vibelog sync`는 시작할 때 스풀을 먼저 처리한다.

## 데이터와 보안

- 데이터 위치: `%LOCALAPPDATA%\VibeLog\` (`vibelog.db`, `spool\`, `tmp\`, `logs\`). Hook 오류는 `spool\_errors.log`에만 남는다.
- 로컬 SQLite가 원본, Notion은 파생본.
- 외부로 나가는 길은 `vibelog note`(`claude -p`, 읽기 전용 도구만 허용)와 `vibelog sync`/게시(Notion) 두 개뿐이며, 둘 다 내가 명령할 때만 열린다.
- 기본 제외 경로: `.git/`, `node_modules/`, `.venv/`, `venv/`, `dist/`, `build/`, `.next/`, `__pycache__/`, `.env*`, `*.pem`, `*.key`, `*.pfx`, `id_rsa*`, `*.sqlite`, `secrets.*`. 프로젝트 루트의 `.vibelogignore`로 추가.
- 토큰 패턴·`password=` 할당·고엔트로피 문자열은 저장 전과 전송 전 두 번 `[REDACTED]` 처리.
- Notion 토큰은 `keyring`(Windows 자격 증명 관리자)에만 저장.

## 개발

```powershell
uv sync                  # 의존성 설치
uv run pytest            # 테스트
uv run vibelog doctor    # 상태 확인
```

- 스택: Python 3.12+, `uv`, typer · pydantic · httpx · keyring · python-ulid · pytest, 표준 `sqlite3`
- 마이그레이션: `migrations/NNN_*.sql` + `PRAGMA user_version`
- 테스트 입력은 `tests/fixtures/`의 실제 Hook 샘플을 쓴다.
- 기능 구현 전에 해당 단계의 인수 테스트(PRD 12장)를 먼저 작성한다.

### 현재 저장소 내용

```text
README.md                   이 문서
CLAUDE.md                   Claude Code 작업 규칙
pyproject.toml              패키지 정의 (uv)
docs/PRD.md                 요구사항 (기준 문서)
migrations/                 001 수집, 002 턴 키, 003 파일 변경, 004 노트, 005 Notion, 006 종료 코드, 007 Troubleshooting, 008 보관
src/vibelog/hook.py         Hook 진입점: stdin → 등록 확인 → 마스킹 → 스풀 (표준 라이브러리만)
src/vibelog/ingest.py       스풀 → SQLite, 중복 제거, 세션·턴 조립, 변경 귀속
src/vibelog/providers/      Claude·Codex·agy 이벤트 정규화 (Codex 종료 코드는 transcript, agy는 result 문구에서 읽음)
src/vibelog/db.py           연결, 마이그레이션, Hook용 projects.json
src/vibelog/snapshot.py     임시 인덱스 Git 스냅샷, 트리 비교
src/vibelog/note.py         자료 모으기 → claude -p → 근거 검사 → DB·Markdown
src/vibelog/schema.py       노트 스키마 (Pydantic)
src/vibelog/notion.py       Notion DB 생성, 페이지 upsert, 승인 상태 동기화
prompts/note.md             노트 생성 지시문
src/vibelog/cli.py          모든 명령 (add, move, pause, resume, install-hooks, doctor, note, notion-setup, sync, sessions, search, week, forget, export)
src/vibelog/__main__.py     python -m vibelog 진입점
scripts/dump_hook.py        M0 임시 Hook: stdin을 fixture로 덤프 (fixture를 다시 모을 때만 사용)
tests/                      M1~M5·P1 인수 테스트, fixtures/claude·codex 실제 Hook 입력 샘플
```

