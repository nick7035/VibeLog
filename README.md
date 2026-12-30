# VibeLog

**AI 코딩 도구로 한 작업을, AI의 말이 아니라 실제 코드 변경을 근거로 기록하는 개인용 CLI 도구**

Claude Code · Codex CLI · Antigravity CLI의 Hook으로 질문, 명령, 코드 변경을 모으고, 턴마다 Git diff를 떠서 "무엇을 물었고 → AI가 무엇을 바꿨고 → 왜 그렇게 정했고 → 검증했는지"를 노트 한 장으로 만들어 Notion에 올린다.

| | |
| --- | --- |
| 형태 | 1인 개발 · 개인용 (Windows 11) |
| 기간 | 2026.11 ~ 2026.12 |
| 스택 | Python 3.12 · SQLite · Pydantic · Typer · httpx · pytest · Git · Notion API |
| 실사용 | 세션 59개 수집, 그중 52개가 팀 프로젝트 Orbit 작업 (2026-12-30 로컬 DB 기준) |

## 왜 만들었나

AI로 코딩하는 일이 많아지면서, 작업 내용을 정리해 주는 나만의 노트 도구가 있으면 좋겠다고 생각했다. 코드는 빨리 늘지만, 며칠 뒤에는 왜 그렇게 짰는지 설명하기 어려웠기 때문이다.

- AI가 "고쳤습니다"라고 한 답과 실제로 바뀐 코드가 다를 수 있다.
- 실패하고 다시 시도한 과정이 남지 않는다.
- AI가 고친 줄과 내가 고친 줄이 섞인다.

그래서 AI의 답을 요약하는 대신, **Git과 명령 실행 결과를 근거로 삼고 근거가 없는 말은 "추론"으로 표시**하는 기록 도구를 만들었다.

## 동작 방식

```mermaid
flowchart LR
    subgraph auto["자동 · 내 PC 안에서만"]
        A["Claude Code · Codex · agy"] -->|Hook| B["hook.py<br/>마스킹 · Git 스냅샷"]
        B --> C["스풀 (JSON 파일)"]
        C -->|1분마다| D["ingest 워커"]
        D --> E[("SQLite")]
    end
    subgraph manual["수동 · 내가 명령할 때만 외부 전송"]
        E --> F["vibelog note<br/>claude -p"]
        F --> G["스키마 · 근거 검사"]
        G --> H["Notion Draft"]
        H -->|내가 승인| I["Published"]
    end
```

## 중요한 결정과 이유

| 결정 | 이유 | 고르지 않은 방법 |
| --- | --- | --- |
| Hook은 마스킹하고 파일로 쓰기만 하고, DB 저장은 워커가 한다 | Hook이 느리거나 실패하면 쓰던 AI 도구까지 멈춘다. 어떤 오류에도 `exit 0`으로 끝낸다 | Hook에서 바로 DB에 저장 |
| 임시 Git 인덱스로 작업 폴더 전체를 스냅샷한다 | 내 staging과 브랜치를 건드리지 않고, 아직 추적하지 않는 새 파일까지 비교할 수 있다 | `git stash create` (추적하지 않는 파일이 빠짐) |
| 변경마다 근거 등급을 붙인다 | 셸 명령으로 바뀐 파일은 AI가 고쳤다고 단정할 수 없다 | 턴 안의 변경을 모두 AI 몫으로 기록 |
| 로컬 SQLite가 원본, Notion은 사본 | Notion이 끊겨도 수집이 이어지고, 외부로 나가는 때를 내가 정한다 | Notion에 바로 저장 |

근거 등급은 네 가지다.

| 등급 | 뜻 |
| --- | --- |
| Observed | diff가 AI의 수정 도구 입력과 일치함 → "AI가 수정" |
| Correlated | 작업 중에 바뀌었지만 도구 입력으로 확인할 수 없음 (셸 명령 등) |
| Uncertain | 동시에 열린 세션 등으로 누가 바꿨는지 불확실함 |
| User | 턴 사이에 내가 직접 고침 |

## 가장 어려웠던 문제: 5번에 1번만 실패하는 테스트

**증상.** 스냅샷 속도를 줄이려고 Git 인덱스를 캐시한 뒤, 변경 감지 테스트가 약 5번에 1번 실패했다. 파일을 고쳤는데도 "변경 없음"으로 나왔다.

**원인.** Git은 파일의 크기와 수정 시각이 같으면 내용을 다시 읽지 않는다. 대신 인덱스와 비슷한 시각에 바뀐 파일은 의심해서 한 번 더 확인한다(racy-index 검사). 캐시를 `copyfile`로 복사하면 인덱스의 수정 시각이 "지금"으로 바뀌어 이 확인이 꺼졌고, 같은 시각에 같은 크기로 바뀐 파일을 놓쳤다.

**해결.** 수정 시각까지 복사하는 `copy2`로 바꿨다. 그리고 파일과 캐시의 시각을 일부러 똑같이 맞춰 이 상황을 **매번** 재현하는 회귀 테스트를 추가했다.

- 코드: [`src/vibelog/snapshot.py`](src/vibelog/snapshot.py)
- 테스트: [`tests/test_m2_snapshot.py`](tests/test_m2_snapshot.py)의 `test_same_size_edit_in_same_timestamp_as_cached_index_is_detected`

## 검증한 방법

이 프로젝트의 코드는 Claude Code와 함께 작성했다. 요구사항과 완료 기준은 [`docs/PRD.md`](docs/PRD.md)에 정하고, AI가 만든 코드는 아래 방법으로 확인했다.

1. **인수 테스트를 먼저 쓴다.** 단계마다 PRD의 인수 조건을 pytest로 옮긴 뒤 구현했다. 현재 테스트 케이스는 283개다. 이 중 "Hook 300ms 이내" 속도 테스트는 PC가 바쁘면 실패할 수 있다.
2. **지어낸 입력을 쓰지 않는다.** 테스트 입력은 실제 CLI에서 받은 Hook 데이터다([`tests/fixtures/`](tests/fixtures)).
3. **하면 안 되는 일도 테스트한다.** 수집 코드가 `git commit`·`reset`·`checkout`을 부르지 않는지, 내 staging이 그대로인지 확인한다.
4. **실제로 쓰면서 확인한다.** 테스트에서 못 본 문제를 실사용에서 찾아 고쳤다. 예: Notion 블록 592개를 지우다 응답이 끊기면 재시도가 400으로 거절되던 문제를 고치고, 테스트용 가짜 Notion도 똑같이 동작하게 맞췄다.

노트를 만드는 AI의 출력도 그대로 믿지 않는다.

- 근거 ID가 없거나 없는 ID를 가리키는 주장은 "추론"으로 바꾼다.
- 테스트 실행 기록이 없으면 AI가 통과했다고 써도 "미실행"으로 적는다.
- 오류를 고쳤다는 말은, 실패한 뒤에 성공한 명령 기록이 있을 때만 "해결"로 적는다.

## 다시 만든다면

- **정해 둔 시간에 노트가 자동으로 만들어지는 예약 기능.** 지금은 노트를 만들 때마다 직접 명령해야 해서 미루게 된다. 예를 들어 9시부터 5시까지 작업한다면, 5시에 그날 작업한 내용이 노트로 정리되게 하고 싶다. 다만 예약은 내가 켠 프로젝트에서만 돌고, 만들어진 노트는 지금처럼 초안으로 올린 뒤 내가 승인하게 할 생각이다.
- **한눈에 보이는 GUI.** 지금은 터미널에서 명령어로만 쓸 수 있다. 세션 목록과 노트 상태를 화면에서 보고, 버튼으로 노트를 만들거나 승인할 수 있게 해서 명령어를 몰라도 쓸 수 있는 도구로 만들고 싶다.

## 데이터와 보안

- 등록한 폴더만 수집하고, 데이터는 `%LOCALAPPDATA%\VibeLog\`에 둔다.
- 외부로 나가는 길은 `vibelog note`(Claude, Notion)와 `vibelog sync`(Notion)뿐이고, 둘 다 내가 명령할 때만 열린다.
- 토큰 패턴, `password=` 할당, 무작위로 보이는 긴 문자열은 저장 전과 전송 전에 두 번 `[REDACTED]`로 가린다.
- `.env*`, `*.pem`, `*.key` 같은 파일은 수집하지 않는다. `.vibelogignore`로 더 뺄 수 있다.
- Notion 토큰은 Windows 자격 증명 관리자에만 저장한다.

## 설치와 사용

자세한 설명은 [`docs/GUIDE.md`](docs/GUIDE.md)에 있다.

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

개발할 때는 `uv sync` 후 `uv run pytest`로 테스트한다.

<details>
<summary>저장소 구조</summary>

```text
README.md                   이 문서
CLAUDE.md                   Claude Code 작업 규칙
pyproject.toml              패키지 정의 (uv)
docs/PRD.md                 요구사항 (기준 문서)
migrations/                 001 수집, 002 턴 키, 003 파일 변경, 004 노트, 005 Notion, 006 종료 코드, 007 Troubleshooting, 008 보관, 009 노트 제목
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

</details>
