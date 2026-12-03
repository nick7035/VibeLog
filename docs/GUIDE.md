# VibeLog 가이드북

설치부터 매일 쓰는 방법, 모든 명령어까지 한 문서로 정리했다.
요구사항과 설계 배경은 [`PRD.md`](PRD.md), 개발 규칙은 [`../CLAUDE.md`](../CLAUDE.md)를 본다.

## 목차

1. [VibeLog가 하는 일](#1-vibelog가-하는-일)
2. [준비물](#2-준비물)
3. [설치](#3-설치)
4. [Notion 연결 (선택)](#4-notion-연결-선택)
5. [매일 쓰는 흐름](#5-매일-쓰는-흐름)
6. [명령어 레퍼런스](#6-명령어-레퍼런스)
7. [데이터 위치와 보안](#7-데이터-위치와-보안)
8. [문제 해결](#8-문제-해결)
9. [업데이트와 제거](#9-업데이트와-제거)

---

## 1. VibeLog가 하는 일

Claude Code·Codex CLI·Antigravity CLI(agy)로 작업하면 Hook이 질문, 도구 호출, 코드 변경을 내 PC에 기록한다.
내가 `vibelog note`를 실행하면 그 기록을 근거로 개발 노트를 만들어 Notion에 Draft로 올린다.

```text
[자동 · 내 PC 안에서만]
CLI Hook → hook.py (마스킹·Git 스냅샷) → spool → 워커(1분마다) → SQLite

[수동 · 내가 명령할 때만 외부 전송]
SQLite → vibelog note (claude -p) → Notion Draft → 내가 Published로 승인
                                    vibelog sync: 승인 상태를 DB에 반영
```

- 수집은 자동이지만 **등록한 프로젝트 폴더만** 대상이다.
- 외부로 나가는 것은 `vibelog note`(Claude 호출, Notion 게시)와 `vibelog sync`(Notion)뿐이다.
- 사용자의 Git 인덱스·브랜치·작업 트리는 건드리지 않는다.

## 2. 준비물

| 항목 | 용도 | 필수 |
| --- | --- | --- |
| Windows 11 | 지원 OS (작업 스케줄러, 자격 증명 관리자 사용) | 필수 |
| Python 3.12 이상 | 실행 환경 | 필수 |
| [`uv`](https://docs.astral.sh/uv/) | 설치·의존성 관리 | 필수 |
| Git | 코드 변경 근거(턴별 diff) | 필수에 가까움. Git이 아닌 폴더도 등록되지만 코드 근거가 제한된다 |
| Claude Code (`claude` 명령) | 수집 대상이자 노트 생성기(`claude -p`) | 필수. 데스크톱 앱(로컬 세션)에서 한 작업도 수집되지만, 노트 생성은 터미널의 `claude` 명령이 필요하다. `where.exe claude`로 경로가 안 나오면 Claude Code CLI를 설치하고 한 번 로그인한다 |
| Codex CLI | 수집 대상 | 선택 (`~/.codex` 폴더가 있으면 자동으로 함께 등록) |
| Antigravity CLI (`agy`) | 수집 대상 | 선택 (`~/.gemini/antigravity-cli` 폴더가 있으면 `~/.gemini/config/hooks.json`에 자동으로 함께 등록. 다른 Hook은 그대로 둔다) |
| Notion 계정 + integration | 노트 게시·승인 | 선택 (없으면 로컬 Markdown만 생성) |

## 3. 설치

먼저 저장소를 clone하고, PowerShell에서 그 폴더로 이동해 순서대로 실행한다.
`-e` 설치는 이 폴더의 코드를 그대로 참조하므로, 설치 후 폴더를 지우거나 옮기면 안 된다.

```powershell
# 0) 저장소 받기 (지우지 않을 위치에)
git clone https://github.com/nick7035/VibeLog.git
cd VibeLog

# 1) vibelog 명령 설치 (-e: 저장소 코드를 그대로 참조)
uv tool install -e .

# 2) Hook과 워커 등록
vibelog install-hooks

# 3) 수집할 프로젝트 등록 (프로젝트마다 한 번)
vibelog add C:\path\to\repo

# 4) 상태 확인
vibelog doctor
```

각 단계가 하는 일:

- **`install-hooks`**
  - `~/.claude/settings.json`에 Hook 6개 이벤트를 등록한다. 다른 Hook은 그대로 두고, 처음 건드릴 때 `settings.json.vibelog-backup`을 남긴다.
  - `~/.codex` 폴더가 있으면 `~/.codex/hooks.json`에도 5개 이벤트를 등록한다.
  - 작업 스케줄러에 `VibeLogIngest`(1분마다 스풀 처리)를 등록한다. 관리자 권한은 필요 없다.
- **`add`**: 등록한 폴더(와 그 하위)에서 일어난 이벤트만 수집한다. 미등록 폴더의 이벤트는 버린다.

설치 후 꼭 할 일:

- **실행 중인 Claude Code 세션을 다시 시작한다.** 그래야 Hook이 적용된다.
- **Codex는 다음에 열 때 Hook 신뢰(review hooks / trust all)를 승인한다.** 승인 전에는 Hook이 실행되지 않는다.
- **실행 중인 agy 세션도 다시 시작한다.**
- `vibelog doctor`의 모든 줄이 `[OK]`인지 확인한다.

> 스마트 앱 컨트롤이 `vibelog.exe`를 막으면 모든 명령을 `python -m vibelog <명령>`으로 실행한다.

## 4. Notion 연결 (선택)

Notion 없이도 노트는 `%LOCALAPPDATA%\VibeLog\notes\`에 Markdown으로 생긴다. Notion에서 읽고 승인하려면 한 번 설정한다.

1. <https://www.notion.so/my-integrations>에서 integration을 만들고 토큰을 복사한다.
2. Notion에 허브로 쓸 빈 페이지를 만든다.
3. 그 페이지의 `⋯` 메뉴 → 연결(Connections)에서 방금 만든 integration을 추가한다.
4. 허브 페이지 URL로 설정을 실행하고, 물어보면 토큰을 붙여 넣는다 (입력은 화면에 보이지 않는다).

```powershell
vibelog notion-setup https://www.notion.so/내-허브-페이지-URL
```

결과:

- 토큰은 Windows 자격 증명 관리자에만 저장된다.
- 허브 아래에 데이터베이스 3개가 생긴다 (같은 이름이 이미 있으면 재사용).

| DB | 내용 | 주요 속성 |
| --- | --- | --- |
| Projects | 프로젝트 목록 | Name, Language, Last Note |
| Dev Notes | 개발 노트 | Title, Project, Tool(Claude/Codex/Antigravity), Status(Draft/Published/Archived), Verification(실행/미실행/실패), Created |
| Troubleshooting | 실패한 명령에서 나온 오류 기록 | Title, Project, Dev Note, Status(해결 여부), Created |

토큰을 바꿀 때는 `vibelog notion-setup <허브 URL> --new-token`.

## 5. 매일 쓰는 흐름

### 5.1 평소: 아무것도 하지 않는다

등록한 프로젝트에서 Claude Code, Codex, agy로 작업하면 수집은 알아서 된다.

### 5.2 작업이 끝나면: 노트 만들기

```powershell
vibelog note
```

오늘 끝난 세션 중 아직 노트가 없는 것마다 노트를 1개씩 만들고 Notion에 Draft로 올린다.
지난번에 실패한 노트가 있으면 함께 다시 시도한다.

특정 범위만 만들고 싶을 때:

```powershell
vibelog sessions                 # 세션 id 확인
vibelog note --session 01a1becb  # 그 세션만
vibelog note --since 2h          # 최근 2시간의 작업
vibelog note --commit a981a4b    # 그 커밋에 들어간 변경 (프로젝트 폴더에서 실행)
```

### 5.3 Notion에서 읽고 승인

1. Dev Notes에서 Draft 노트를 연다.
2. AI가 쓴 내용은 토글 안에 있다. 내 생각은 **"내 메모"** 아래에 적는다 (노트를 다시 만들어도 덮어쓰지 않는다).
3. 괜찮으면 Status를 `Published`로 바꾼다. 남길 필요가 없는 노트는 `Archived`로 바꾼다.
4. 승인 상태를 로컬에 반영한다.

```powershell
vibelog sync
```

Published 노트는 `vibelog note`가 다시 만들지 않는다. 굳이 다시 만들려면 `--force`를 붙인다.

### 5.4 노트 읽는 법

- 노트에 근거 ID는 보이지 않는다. 표시가 없는 주장은 실제 이벤트·파일 변경에 연결된 것이다 (연결은 로컬 DB에 남는다).
- 근거가 없는 주장은 **"추론"**으로 표시된다.
- 테스트 로그가 없으면 검증은 **"미실행"**이다. VibeLog는 검증 성공을 지어내지 않는다.
- 근거 수준: Claude의 편집, Codex의 `apply_patch`, agy의 `edit_file`·`write_file`은 **Observed**(직접 관찰), Codex·agy 명령으로 생긴 변경은 **Correlated**(시점으로 연결).

### 5.5 예전에 겪은 오류 찾기

```powershell
vibelog search "Executable doesn't exist"
vibelog search playwright timeout --project pixel-spike
```

지난 트러블슈팅 항목의 원인과 해결을 최신순으로 보여준다. 로컬 DB만 읽으므로 오프라인에서도 된다.

### 5.6 주 1회: 주간 회고

```powershell
vibelog sync    # 먼저 Notion의 승인 상태를 가져온다
vibelog week    # 이번 주 (지난 주는 --last)
```

이번 주 승인 수와 목표(3개), 정리할 Draft, 노트가 없는 세션, 미해결 트러블슈팅을 한 화면에 보여준다.
화면을 보고 Draft를 승인하거나, 빠진 세션의 노트를 `vibelog note --session <id>`로 만든다.

## 6. 명령어 레퍼런스

### 한눈에 보기

| 명령 | 하는 일 | 외부 전송 |
| --- | --- | --- |
| `install-hooks` | Hook·워커 등록/제거 | 없음 |
| `add <경로>` | 프로젝트 등록 | 없음 |
| `move <이전> <새>` | 폴더 이동 수동 연결 | 없음 |
| `pause [프로젝트]` / `resume [프로젝트]` | 수집 일시정지 / 재개 | 없음 |
| `doctor` | 상태 점검 | Notion 연결 확인 |
| `sessions` | 최근 세션 목록 | 없음 |
| `note` | 노트 생성 → Notion Draft | Claude, Notion |
| `sync` | 승인 상태 반영, 밀린 게시 | Notion |
| `search <말>` | 트러블슈팅 검색 | 없음 |
| `week` | 주간 회고 화면 | 없음 |
| `notion-setup <허브>` | Notion 연결 설정 | Notion |
| `forget --session <id>` | 세션·노트 삭제 | Notion(휴지통) |
| `export` | 전체 데이터 JSON 내보내기 | 없음 |

모든 명령은 `vibelog <명령> --help`로 도움말을 볼 수 있다.

### `vibelog install-hooks`

Claude Code Hook, Codex Hook(Codex가 있을 때), Antigravity Hook(agy가 있을 때), 워커 작업을 등록한다. 여러 번 실행해도 중복 등록되지 않는다.

| 옵션 | 설명 |
| --- | --- |
| `--uninstall` | VibeLog Hook과 워커 작업만 제거한다. 다른 Hook과 수집된 데이터는 그대로 둔다 |

Python 위치가 바뀌었거나(재설치, 가상 환경 변경) `doctor`가 "Hook 명령의 파일이 없습니다"라고 하면 다시 실행한다.

### `vibelog add <경로>`

프로젝트를 등록한다. 프로젝트 이름은 폴더 이름이 된다.

- 이미 등록된 경로면 알려주고 끝난다.
- 같은 리포(첫 커밋이 같음)인데 기존 경로가 사라졌으면 "기존 프로젝트 이동으로 연결할까요?"를 묻는다. 폴더를 옮긴 경우 `y`.
- Git 커밋이 없는 폴더도 등록되지만 코드 근거가 제한된다.

### `vibelog move <이전 경로> <새 경로>`

폴더를 옮겼는데 `add`가 알아보지 못할 때(Git이 아닌 폴더 등) 기록을 새 경로에 연결한다.

### `vibelog pause [프로젝트]` / `vibelog resume [프로젝트]`

수집을 멈추거나 다시 켠다. 프로젝트는 경로나 이름으로 지정하고, 생략하면 전체에 적용한다.

```powershell
vibelog pause              # 전체 일시정지
vibelog pause VibeLog      # 이름으로
vibelog resume C:\path\to\repo
```

일시정지 중의 이벤트는 스풀에도 남지 않는다 (나중에 복구할 수 없다).
한 세션만 잠깐 끄려면 환경 변수 `VIBELOG_DISABLE=1`을 준 상태로 CLI를 실행한다.

### `vibelog doctor`

한 화면에서 상태를 점검한다. `[OK]`는 정상, `[!!]`는 확인이 필요하다.

| 줄 | 의미 |
| --- | --- |
| Hook N/6 이벤트 등록 | Claude Code Hook 등록 상태 |
| Codex Hook N/5 이벤트 등록 | Codex Hook 등록 상태 (`~/.codex`가 있을 때만) |
| Antigravity Hook N/4 이벤트 등록 | agy Hook 등록 상태 (`~/.gemini/antigravity-cli`가 있을 때만) |
| 워커 작업 'VibeLogIngest' | 작업 스케줄러 상태 (준비/실행 중이면 정상) |
| 스풀 대기 | 아직 DB로 옮기지 않은 이벤트. 3분 넘게 남아 있으면 워커가 멈춘 것 |
| 마지막 Hook / ingest 오류 | 최근 오류 한 줄 |
| 등록 프로젝트 | 프로젝트별 수집/일시정지, 폴더 존재 여부 |
| DB | 세션·턴·이벤트·파일 변경 수, 마지막 이벤트 시각(UTC) |
| 턴에 연결되지 않은 이벤트 | 턴에 붙지 못한 이벤트 수 |
| Notion | 토큰·연결 상태 |
| 최근 이벤트가 버려진 미등록 폴더 | 최근 7일 안에 작업했지만 등록되지 않은 폴더. 수집하려면 `add` |

### `vibelog sessions`

최근에 작업한 세션부터 한 줄씩 보여준다 (턴이 있는 세션만). 이어서 작업한(resume) 세션도 마지막 작업 시각으로 정렬된다.

```text
11-16 11:45  32592b2a  VibeLog      Claude* -          다음 단계 진행하자
11-09 14:33  01a1becb  VibeLog      Codex   published  Codex 종료 코드 status 대체 경로 테스트 추가…
```

| 칸 | 의미 |
| --- | --- |
| 1 | 마지막 활동 시각 (로컬 시간) |
| 2 | 세션 id 앞 8자리. `--session`에 쓴다 |
| 3 | 프로젝트 |
| 4 | 도구. 뒤의 `*`는 진행 중인 세션 |
| 5 | 노트 상태: `-`(없음), `pending`(생성 실패, 재시도 대기), `draft`, `published`, `archived`(Notion에서 보관·휴지통) |
| 6 | 노트 제목 (Notion 페이지와 같음). 노트가 없으면 첫 질문 |

| 옵션 | 기본 | 설명 |
| --- | --- | --- |
| `--limit N` | 15 | 보여줄 세션 수 |

### `vibelog note`

노트를 만들어 로컬 Markdown으로 저장하고, Notion이 설정돼 있으면 Draft로 올린다.
시작할 때 스풀을 먼저 처리하므로 방금 끝난 작업도 포함된다.

| 옵션 | 설명 |
| --- | --- |
| (없음) | 오늘 끝난 세션 중 노트가 없는 것마다 1개씩 |
| `--session <id>` | 특정 세션. id는 앞부분만 써도 된다 |
| `--commit <sha>` | 그 커밋의 파일을 바꾼 턴들. **등록된 프로젝트 폴더 안에서** 실행한다 |
| `--since <기간>` | 최근 기간. `30m`, `2h`, `1d` 형식 |
| `--force` | Published 노트도 다시 만든다 (AI 토글 안을 덮어씀. "내 메모"와 Status는 유지) |
| `--allow-large` | 자료가 300KB를 넘어도 만든다. 턴이 아주 많은 세션은 Claude 사용량을 많이 쓴다 |

- `--session`, `--commit`, `--since`는 하나만 쓸 수 있다.
- 노트 생성에는 `claude -p`를 Sonnet 모델로 쓴다 (읽기 전용 도구 `Read,Grep,Glob`만 허용, 이 호출 자체는 수집되지 않는다).
- 자료에는 질문, AI 답변(1,000자까지), 변경 파일(파일마다 한 줄)과 함께 명령은 첫 줄만 들어간다. 성공한 명령의 출력은 빠지고 실패·테스트 출력만 들어간다.
- 생성에 실패한 노트는 다음 `vibelog note`에서 자동으로 다시 시도한다.
- Notion 게시에 실패하면 다음 `vibelog sync`에서 다시 시도한다.

### `vibelog sync`

1. 스풀에 남은 이벤트를 DB로 옮긴다.
2. Notion Dev Notes의 Status(Draft/Published)와 직접 고친 Title을 로컬 DB에 반영한다.
3. 아직 올라가지 않았거나 내용이 바뀐 노트를 게시한다.

**보관.** Notion에서 Status를 `Archived`로 바꾸거나 페이지를 휴지통으로 보내면 `sync`가 그 노트를 보관으로 표시한다.
보관한 노트는 `vibelog week`의 정리할 Draft와 미해결 트러블슈팅에서 빠지고, `vibelog sessions`에 `archived`로 나온다.
Status를 Draft나 Published로 되돌리거나 휴지통에서 복원하면 다음 `sync`가 보관을 푼다. 승인 상태는 바뀌지 않는다.
휴지통으로 보낸 페이지는 다시 만들지 않는다.

**제목.** 노트 제목은 Notion에서 Title을 직접 고치면 된다. 다음 `vibelog sync`가 고친 제목을 로컬에 저장하고(`제목 반영: 옛 제목 → 새 제목`), 노트를 다시 만들어도 그 제목을 유지한다.

### `vibelog search <찾을 말...>`

지난 트러블슈팅 항목을 찾는다. 말을 여러 개 쓰면 모두 들어간 항목만 나온다. 오류 메시지 일부를 그대로 쓰면 된다.

| 옵션 | 기본 | 설명 |
| --- | --- | --- |
| `--project <이름>` | 전체 | 프로젝트 이름으로 좁힌다 |
| `--limit N` | 10 | 보여줄 항목 수 |

결과에는 날짜, 프로젝트, 해결 여부, 제목과 함께 원인·해결·노트 경로·Notion 링크가 나온다.

### `vibelog week`

주간 회고용 화면. 로컬 DB만 읽는다. 한 주는 월요일부터 일요일까지다.

```text
2026-11-16 ~ 11-22 (이번 주)
승인: 1/3
최근 4주 (월요일 기준): 10-26 0개 · 11-02 3개 · 11-09 3개 · 11-16 1개
목표 연속 달성: 2주
(승인 상태는 마지막 vibelog note/sync 때 Notion에서 가져온 값)

정리할 Draft 1개
  11-16  VibeLog  노트 제목
         https://www.notion.so/...

노트가 없는 세션 1개 (vibelog note --session <id>)
  11-16 11:45  32592b2a  VibeLog  Claude*  첫 질문

미해결 트러블슈팅 없음
```

| 옵션 | 설명 |
| --- | --- |
| `--last` | 지난 주를 본다 |

- **승인:** 그 주에 **만든** 노트 중 Published 수다. 승인한 날짜가 아니라 노트를 만든 날짜의 주로 센다.
- **목표 연속 달성:** 주 3개 승인을 연속으로 채운 주 수. 진행 중인 이번 주가 아직 3개가 안 되면 지난 주부터 센다.
- **정리할 Draft, 미해결 트러블슈팅:** 주와 상관없이 전부, 오래된 순. Notion에서 보관(Archived)하거나 휴지통으로 보낸 노트와 그 항목은 빠진다. 더 볼 필요가 없는 Draft는 Notion에서 Archived로 바꾸고 `vibelog sync`를 실행한다.
- **노트가 없는 세션:** 그 주에 시작한 세션 중 세션 노트가 없는 것. 변경 파일이 없고 턴이 3개 미만인 세션은 뺀다. 생성에 실패해 대기 중인 노트의 세션은 여기에 나온다.
- Notion을 조회하지 않으므로 최신 승인 상태를 보려면 먼저 `vibelog sync`를 실행한다.

### `vibelog notion-setup <허브 URL 또는 ID>`

[4장](#4-notion-연결-선택) 참고. 다시 실행해도 기존 DB를 재사용한다.

| 옵션 | 설명 |
| --- | --- |
| `--new-token` | 저장된 토큰이 있어도 새로 입력한다 |

### `vibelog forget --session <id>`

세션을 DB와 스풀에서 지우고, 그 내용이 들어간 노트를 지운다. Notion 페이지는 휴지통으로 보낸다. **되돌릴 수 없다.**

| 옵션 | 설명 |
| --- | --- |
| `--session <id>` | 필수. 앞부분만 써도 된다 |
| `--notes-only` | 세션 기록은 남기고 노트만 지운다. 이후 `vibelog note`로 다시 만들 수 있다 |
| `--yes`, `-y` | 확인을 묻지 않는다 |

- 민감한 내용이 수집됐을 때는 `forget --session <id>`, 노트만 마음에 들지 않을 때는 `--notes-only`를 쓴다.
- 여러 세션이 섞인 노트(`--since`, `--commit`으로 만든 것)는 통째로 지워진다.
- Notion 휴지통 이동에 실패하면 삭제를 멈춘다. 연결을 확인하고 다시 실행하면 이어서 진행한다.

### `vibelog export`

모든 데이터를 JSON 파일 하나로 내보낸다.

| 옵션 | 기본 | 설명 |
| --- | --- | --- |
| `--output <파일>`, `-o` | `%LOCALAPPDATA%\VibeLog\exports\vibelog-export-<날짜-시각>.json` | 저장할 파일 |

## 7. 데이터 위치와 보안

모든 데이터는 `%LOCALAPPDATA%\VibeLog\`에 있다.

| 경로 | 내용 |
| --- | --- |
| `vibelog.db` | 원본 데이터 (SQLite). Notion은 파생본이다 |
| `notes\` | 노트 Markdown |
| `spool\` | Hook이 쓴 이벤트 대기열. `_errors.log`(Hook 오류), `_failed\`(처리 실패), `_dropped\`(미등록 폴더 기록) |
| `logs\ingest.log` | 워커 오류 |
| `exports\` | `export` 결과 |
| `tmp\` | 임시 파일 |

보안:

- **기본 제외 경로:** `.git/`, `node_modules/`, `.venv/`, `venv/`, `dist/`, `build/`, `.next/`, `__pycache__/`, `.env*`, `*.pem`, `*.key`, `*.pfx`, `id_rsa*`, `*.sqlite`, `secrets.*`. 이 파일들의 내용은 스풀·DB·프롬프트·Notion 어디에도 들어가지 않는다.
- **추가 제외:** 프로젝트 루트에 `.vibelogignore` 파일을 만들어 패턴을 한 줄에 하나씩 적는다 (`#`으로 시작하는 줄은 주석).
- **마스킹:** 토큰 패턴, `password=` 할당, 고엔트로피 문자열은 저장 전과 전송 전에 `[REDACTED]`로 바뀐다.
- **토큰:** Notion 토큰은 Windows 자격 증명 관리자에만 저장한다.
- **보존 기간:** 이벤트 원문(payload)은 90일 뒤 지워진다. 세션·턴·노트는 남는다.

## 8. 문제 해결

| 증상 | 확인·조치 |
| --- | --- |
| `vibelog.exe`가 차단된다 | 스마트 앱 컨트롤. `python -m vibelog <명령>`으로 실행 |
| 세션이 수집되지 않는다 | `vibelog doctor` → 프로젝트 등록 여부, "버려진 미등록 폴더" 목록 확인 → `vibelog add <경로>`. 등록 후 Claude Code 세션을 다시 시작 |
| Codex 세션만 수집되지 않는다 | Codex에서 Hook 신뢰를 승인했는지 확인. `doctor`의 Codex Hook 줄이 5/5인지 확인 |
| agy 세션만 수집되지 않는다 | `doctor`의 Antigravity Hook 줄이 4/4인지 확인. agy를 다시 시작. agy 로그(`~/.gemini/antigravity-cli/log/`)에 `loaded N named hooks`가 찍히는지 확인 |
| `[!!] Hook N/6` 또는 "Hook 명령의 파일이 없습니다" | `vibelog install-hooks` 다시 실행 |
| `[!!] 워커 작업: 등록 안 됨` | `vibelog install-hooks` 다시 실행. 워커가 없어도 이벤트는 스풀에 쌓이고, `note`·`sync`·`forget`·`export`가 시작할 때 처리한다. 수동 처리는 `python -m vibelog.ingest` |
| `[!!] 스풀 대기`가 3분 넘게 남는다 | 워커가 멈춤. 작업 스케줄러에서 `VibeLogIngest` 확인, `logs\ingest.log` 확인 |
| `만들 노트가 없습니다` | 기본 범위는 "오늘 끝난 세션"이다. 진행 중이거나 어제 세션은 `vibelog sessions`로 id를 찾아 `--session`으로 지정 |
| `현재 폴더가 등록된 프로젝트가 아닙니다` | `--commit`은 프로젝트 폴더 안에서 실행해야 한다 |
| `Published 노트. 다시 만들려면 --force` | 승인한 노트는 보호된다. 정말 다시 만들려면 `--force` |
| `자료 N KB가 기준 300KB를 넘어 만들지 않았습니다` | 사용량 보호. 턴이 많은 세션이면 `--since`로 범위를 줄이거나, 그래도 만들려면 `--allow-large` |
| `Notion 설정이 없어 로컬에만 저장했습니다` | `vibelog notion-setup <허브 URL>` 실행 후 `vibelog sync` |
| Notion 게시 실패 | 네트워크와 integration 연결(허브 페이지의 Connections)을 확인하고 `vibelog sync` |
| 수집되면 안 되는 내용이 들어갔다 | `vibelog forget --session <id>`, 이후 `.vibelogignore`에 경로 추가 |

## 9. 업데이트와 제거

**업데이트.** `-e`(편집 가능) 설치라 저장소 코드를 바꾸거나 `git pull`하면 바로 반영된다.
의존성이 바뀌었으면 `uv tool install -e . --force`, Python 경로가 바뀌었으면 `vibelog install-hooks`를 다시 실행한다.
DB 마이그레이션은 명령을 실행할 때 자동으로 적용된다.

**제거.**

```powershell
vibelog install-hooks --uninstall   # Hook과 워커 작업 제거
uv tool uninstall vibelog           # 명령 제거
```

데이터까지 지우려면 `%LOCALAPPDATA%\VibeLog\` 폴더를 삭제한다 (필요하면 먼저 `vibelog export`).
Notion 토큰은 Windows 자격 증명 관리자에서, Notion 페이지는 Notion에서 직접 지운다.
