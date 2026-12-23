# VibeLog PRD v1.14 (1인 개발판)

Dec 23, 2026 · @지욱

## v1.13 대비 변경 요약 (v1.14)

재시도가 빈약한 노트를 만들지 않게 합니다(P1). 2026-12-18 실사용에서 141개 질문 세션의 첫 출력은 충실했지만 작업 흐름 항목 뒤에 쓸모없는 조각이 붙어 JSON 문법이 깨졌고, 재시도는 분량이 1/4로 줄고 프롬프트 점수도 없는 노트를 냈는데 검사를 통과했습니다.

| 항목 | v1.13 | v1.14 | 이유 |
| --- | --- | --- | --- |
| JSON 문법이 깨졌을 때의 재시도 | 자료 전체를 다시 보내 새로 씀 | 깨진 출력만 보내 문법만 고침 | 내용 유지, 사용량 절약 |
| 그 밖의 재시도 | "JSON 객체 하나만 다시 출력하라" | 내용 규칙을 지켜 분량을 줄이지 말고 전체를 다시 쓰라고 함 | 짧아진 노트 방지 |
| `prompt_review`가 빠진 새 노트 | 통과("채점 없음") | 질문이 있는 범위면 실패로 보고 재시도 | 빠진 노트가 조용히 저장됨 |
| 거절된 출력 | 성공하면 이유도 지워짐 | `tmp/note-<id>/rejected.json`에 이유와 출력(마스킹 후) | 재시도 원인 확인 |

## v1.12 대비 변경 요약 (v1.13)

노트 생성에 실제로 든 사용량을 남깁니다(P1). v1.12까지는 `claude -p` 결과 JSON에서 노트 텍스트(`result`)만 꺼내고 토큰 수와 비용은 버려, 큰 세션을 다시 만들 때 얼마나 드는지 추정만 할 수 있었습니다. 2026-12-16 확인: "1+1" 같은 짧은 프롬프트도 `claude -p` 한 번에 입력 약 14만 토큰(Claude Code 자체 지시문·도구·설정)이 듭니다.

| 항목 | v1.12 | v1.13 | 이유 |
| --- | --- | --- | --- |
| `claude -p` 사용량 | 버림 | `tmp/note-<id>/usage.json`에 시도마다 한 항목(재시도 포함) | 실제 사용량 확인 |

## v1.11 대비 변경 요약 (v1.12)

노트를 만든 뒤 같은 세션에서 대화를 이어가면 `vibelog sessions`가 그 노트 뒤에 쌓인 턴 수를 보여줍니다(P1). v1.11까지는 노트가 있는 세션이 `draft`/`published`로만 나와, 노트를 다시 만들어야 하는지 알 수 없었습니다. 2026-12-10 사용자 결정: 새 턴은 모두 세고 그중 파일 변경 수를 함께 보여주며, 진행 중인 세션도 표시하고, 표시는 `vibelog sessions`에만 하고, 자동으로 다시 만들지는 않습니다.

| 항목 | v1.11 | v1.12 | 이유 |
| --- | --- | --- | --- |
| `vibelog sessions` 노트 칸 | `draft`, `published`, `archived`, `-` | 노트 뒤에 턴이 늘었으면 `draft +3 (변경 1)`처럼 새 턴 수와 그 턴들의 파일 변경 수(0이면 생략) | 노트를 다시 만들 세션을 알기 |
| 세션 노트의 `scope_json.turn_ids` | 노트 행을 만들 때의 턴 | 생성에 성공할 때 실제로 자료에 넣은 턴으로 갱신 | 실패 재시도 사이에 늘어난 턴을 새 턴으로 잘못 세지 않기 |
| 다시 만들기 | `vibelog note --session <id>` | 그대로. 자동 재생성 없음 | `claude -p` 사용량 보호, Published는 `--force` 규칙 유지 |

## v1.10 대비 변경 요약 (v1.11)

Antigravity CLI(`agy`)를 세 번째 수집 도구로 추가합니다(P1). 2026-12-03 agy 1.5.22 실사용 샘플(`tests/fixtures/agy/`)로 Hook 6종이 모두 오고, stdout을 비워도 agy가 멈추지 않으며, Hook 입력의 `toolCall.args`에 파일 수정 전후 내용과 명령 결과(`result`)가 들어 있음을 확인했습니다. 조사 기록은 `docs/agy-research.md`입니다.

| 항목 | v1.10 | v1.11 | 이유 |
| --- | --- | --- | --- |
| 수집 도구 | Claude Code, Codex CLI | + Antigravity CLI (`hook.py --provider agy`, `~/.gemini/config/hooks.json`) | 실제로 쓰는 도구 |
| agy 근거 수준 | 없음 | edit\_file·write\_file 변경은 Observed, 명령으로 바뀐 파일은 Correlated | 수정 전후 문자열이 Hook에 남음 (Claude Edit/Write와 같은 규칙) |
| Notion Tool 속성 | Claude/Codex | Claude/Codex/Antigravity | |

## v1.9 대비 변경 요약 (v1.10)

노트를 읽기 쉽게 근거 ID를 화면에서 뺍니다. 그리고 큰 세션을 다시 만들다 Claude 사용량을 다 쓰는 일을 막습니다. 2026-12-02 실사용에서 139턴 세션 노트를 다시 만들 때 자료가 1.28MB였고, 그날 사용량 한도를 다 썼습니다.

| 항목 | v1.9 | v1.10 | 이유 |
| --- | --- | --- | --- |
| 노트 본문 | 주장마다 `E12, F3` 같은 근거 ID, 끝에 근거 목록 | 근거 ID와 근거 목록을 보여주지 않음. 근거 없는 주장의 "추론" 표시는 그대로 | 읽을 때 ID가 방해됨. 근거 연결은 `note_evidence`에 남아 추론 판정에 계속 쓰임 |
| 생성 모델 | `claude -p` 기본 모델 | 모두 Sonnet (`--model sonnet`) | 사용량 보호 |
| 자료의 명령 | 명령 전문 + 출력(1,500자) | 명령은 첫 줄 200자까지, 성공한 일반 명령의 출력은 뺌. 실패·테스트 출력은 그대로 | 노트의 목적은 내가 한 질문과 작업을 파악하는 것이라 명령은 의도만 알면 됨. 트러블슈팅 항목의 명령 원문은 그대로 |
| 자료의 변경 파일 | 턴·파일마다 한 줄, diff 전문은 큰 파일 5개 | 파일마다 한 줄(턴과 +/- 합침, 근거 ID는 그 파일의 마지막 변경), diff 전문은 3개 | 큰 세션에서 표가 3,400줄이 됨 |
| 자료의 AI 답변 | 3,000자 | 1,000자 | 질문과 작업을 이해할 만큼만 |
| `vibelog note` | 자료 크기 상한 없음 | 지시문+자료가 300KB를 넘으면 `claude -p`를 부르지 않고 크기를 알림. `--allow-large`로 그래도 만듦 | 사용량 보호 |

## v1.8 대비 변경 요약 (v1.9)

Notion에서 노트 제목을 직접 고칠 수 있습니다. v1.8까지는 노트를 다시 만들어 페이지를 갱신할 때 AI 제목으로 덮어썼습니다. 또 `vibelog sessions`가 시작 시각이 아니라 마지막 활동 시각으로 정렬해, 이어서 작업한(resume) 세션의 오늘 작업이 옛 날짜 줄에 묻히지 않습니다.

| 항목 | v1.8 | v1.9 | 이유 |
| --- | --- | --- | --- |
| notes 테이블 | AI 제목만 (body\_json) | `title`(Notion에서 고친 제목, 없으면 NULL) 추가 | 내가 고친 제목을 재생성 뒤에도 지키기 |
| `vibelog sync` | Title 속성을 덮어씀 | Notion Title이 보낸 값과 다르면 로컬에 저장하고, 이후 게시 때 그 제목을 보냄 | 제목은 Notion에서 고치는 것이 자연스러움 |
| `vibelog sessions` | 시작 시각 표시·정렬 | 마지막 활동 시각 표시·정렬 | 이어서 작업한 세션도 오늘 작업으로 보이게 |

## v1.7 대비 변경 요약 (v1.8)

Notion에서 정리한 노트(Status를 Archived로 바꿨거나 페이지를 휴지통으로 보낸 것)를 로컬에서도 "보관"으로 기억합니다. v1.7까지는 이런 노트가 로컬에 Draft로 남아 `vibelog week`의 "정리할 Draft"에서 빠지지 않았습니다.

| 항목 | v1.7 | v1.8 | 이유 |
| --- | --- | --- | --- |
| notes 테이블 | status만 | `archived`(0/1) 추가 | Archived·휴지통은 승인 상태와 별개라 status를 덮어쓰지 않고 따로 표시 |
| `vibelog sync` | Draft/Published만 가져옴, Archived·휴지통은 무시 | Archived·휴지통이면 보관으로 표시, 되돌리면 해제 | Notion에서 정리한 것을 로컬이 알게 하기 |
| `vibelog week` | Draft·미해결 항목 전부 | 보관한 노트와 그 항목은 뺌 | 이미 정리한 것을 회고 때마다 다시 보지 않기 |

## v1.6 대비 변경 요약 (v1.7)

주 1회 15분 회고(14장)를 터미널 한 화면으로 돕습니다. North Star(주 3개 승인, 4주 연속)를 몇 주째 채우고 있는지와, 회고 때 정리할 것(Draft, 노트가 없는 세션, 미해결 트러블슈팅)을 모아 보여줍니다. 로컬 DB만 읽고 외부로 아무것도 보내지 않습니다.

| 항목 | v1.6 | v1.7 | 이유 |
| --- | --- | --- | --- |
| 명령 | - | `vibelog week [--last]` | 주간 회고 때 Notion을 뒤지지 않고 이번 주 상태와 정리할 것을 보기 |

## v1.5 대비 변경 요약 (v1.6)

Troubleshooting 기록을 터미널에서 찾습니다. 같은 오류를 다시 만났을 때 Notion을 열지 않고 오류 메시지로 지난 원인과 해결을 봅니다. 로컬 DB만 읽고 외부로 아무것도 보내지 않습니다.

| 항목 | v1.5 | v1.6 | 이유 |
| --- | --- | --- | --- |
| 명령 | - | `vibelog search <검색어…> [--project] [--limit]` | 오류를 다시 만났을 때 지난 해결을 바로 찾기 |

## v1.4 대비 변경 요약 (v1.5)

P1 Troubleshooting DB를 정의합니다. 근거는 실패한 명령입니다. 실패 명령(Claude `PostToolUseFailure`, Codex 종료 코드≠0, 출력에 실패 요약이 있는 테스트)을 근거 ID와 함께 자료에 넣고, `vibelog note`의 같은 `claude -p` 호출이 기록할 가치가 있는 것만 골라 증상·원인·해결로 정리합니다. 해결 여부는 AI가 아니라 VibeLog가 근거로 정합니다.

| 항목 | v1.4 | v1.5 | 이유 |
| --- | --- | --- | --- |
| 노트 내용 | 시도와 실패 | + 트러블슈팅(실패 명령 → 증상, 원인, 해결) | 같은 오류를 다시 만났을 때 찾아보기 위해 |
| 로컬 DB | 7개 테이블 | + troubleshooting | 항목별 Notion 게시 상태 |
| Notion | Projects, Dev Notes | + Troubleshooting (Dev Note·Project 관계) | 오류별로 모아 보기 |

## v1.3 대비 변경 요약 (v1.4)

Codex의 apply\_patch 파일 수정을 근거로 씁니다. 실사용(codex-cli 0.167.0)에서 apply\_patch가 PostToolUse(`tool_name: "apply_patch"`)로 오고 `tool_input.command`에 패치 전문이 들어 있음을 확인했습니다. Claude Edit처럼 diff와 대조할 수 있으므로 Codex 변경도 Observed가 될 수 있습니다.

| 항목 | v1.3 | v1.4 | 이유 |
| --- | --- | --- | --- |
| Codex 근거 수준 | 모두 Correlated (Git diff만) | apply\_patch로 고친 파일은 Observed, 셸 명령으로 바뀐 파일은 Correlated | apply\_patch 패치 전문이 Hook에 남음 |

## v1.2 대비 변경 요약 (v1.3)

노트에 "프롬프트 점수"를 넣습니다. 기록을 읽다 보니 작업 과정만큼 내가 질문을 어떻게 했는지가 결과를 좌우했습니다. 노트마다 그 범위의 내 질문을 고정 루브릭으로 100점 만점 채점하고, 근거 있는 피드백을 남겨 프롬프팅을 개선합니다.

| 항목 | v1.2 | v1.3 | 이유 |
| --- | --- | --- | --- |
| 노트 내용 | 작업 흐름, 결정과 이유, 남은 일 | + 프롬프트 점수(100점)와 피드백 | 질문 습관을 고치는 데 씀 |

## v1.1 대비 변경 요약 (v1.2)

v1.2는 제품의 성격을 학습 자료에서 개발 과정 기록으로 바꿉니다. 실제로 노트를 읽어 보니, 필요한 것은 복습이 아니라 내가 한 작업의 과정을 문서로 파악하는 일이었습니다. 수집, Git 귀속, 근거 검사는 그대로입니다.

| 항목 | v1.1 | v1.2 | 이유 |
| --- | --- | --- | --- |
| 제품 성격 | 학습 노트 + 복습 | 개발 과정 기록 (독자는 나) | 지난 작업을 파악하는 것이 실제 쓰임 |
| 노트 내용 | 배운 개념, 자기 점검 질문 | 작업 흐름, 결정과 이유, 남은 일 | 다시 시작할 때 필요한 정보 |
| 복습 | MVP에 최소 형태 | 제거 (퀴즈·간격 반복 P1도 제거) | 범위 축소, M4가 작아짐 |
| Notion DB | Projects, Study Notes, Concepts | Projects, Dev Notes | Concepts는 복습용이었음 |
| 성공 지표 | 노트를 읽고 복습하는가 | 노트로 맥락을 되찾는가 | 제품 성격 변경 |
| 노트 단위 | 세션 기본 | 세션 기본 (유지) | 기능 단위는 `--commit`, `--since`로 충분 |

## v1.0 대비 변경 요약

v1.1의 목표는 혼자서 주말과 저녁 시간으로 약 8주 안에 '매일 쓰는 도구'를 만드는 것입니다. 그래서 범위를 절반 이하로 줄이고, 기술 스택을 Python 하나로 통일했습니다.

| 항목 | v1.0 | v1.1 | 이유 |
| --- | --- | --- | --- |
| 스택 | Tauri + React + Python | Python 단일 (CLI + 워커) | Tauri에 Python sidecar를 붙이는 Windows 패키징이 1인 개발에서 가장 큰 시간 낭비 |
| UI | 데스크톱 앱 5개 화면 | Notion이 UI (Draft → 승인) + CLI | 검토·편집·검색 화면을 직접 만들 필요가 없음 |
| 노트 생성 LLM | 미정 (LLM API) | `claude -p` 헤드리스 모드 | 별도 API 키·비용 관리 불필요, 리포를 직접 읽을 수 있음 |
| 노트 단위 | 미정 (턴 단위로 읽힘) | 작업 단위 (세션 또는 커밋) | 턴 단위는 하루 수십 개라 읽히지 않음 |
| Codex 수집 | Claude와 동일 취급 | Git diff 중심, 2순위 | Codex PostToolUse는 Bash 전용이라 apply\_patch 파일 수정이 안 잡힘 |
| Git 귀속 | 전후 비교 (방법 미정) | 임시 인덱스 + write-tree 스냅샷 | 사용자 staging을 건드리지 않고 미추적 파일까지 포함 |
| 복습 | P1 | MVP에 최소 형태 (Next Review 날짜) | 복습 없는 학습 시스템은 기록 보관소 |
| Notion 충돌 | 해시 비교 + 버전 정책 | AI 영역만 갱신, 사용자 영역 불가침 | 충돌 로직 자체를 없앰 |
| 워커 실행 | 미정 | Windows 작업 스케줄러 (1분마다) + 수동 실행 | 상주 프로세스 관리 단순화 |
| 일정 | 없음 | 주 단위 마일스톤 | 1인 개발은 일정이 없으면 끝나지 않음 |

## 1. 제품 정의와 1인 개발 원칙

VibeLog는 Claude Code와 Codex CLI로 한 작업을 모아, 실제 코드 변경을 근거로 한 개발 기록을 Notion에 만드는 개인용 도구입니다. 사용자도 개발자도 독자도 나 한 명입니다.

**대상 환경:** Windows 11, Git 프로젝트, Python 3.12+, Claude Code 구독. 다른 OS와 타인 배포는 고려하지 않습니다.

**핵심 가치:** "내가 물어본 것 → AI가 바꾼 코드 → 결정과 이유 → 검증 여부 → 남은 일"을 한 노트로 잇습니다.

**1인 개발 원칙**

1. **내가 매일 쓰는 것이 최우선입니다.** 2주차부터 실제 프로젝트에 켜 두고, 불편한 것만 고칩니다.
2. **만들지 않아도 되는 것은 만들지 않습니다.** UI는 Notion, 편집기는 Notion, LLM은 `claude -p`, 스케줄러는 Windows 작업 스케줄러를 씁니다.
3. **언어는 하나만 씁니다.** Python으로 Hook, 워커, 분석, 동기화를 모두 처리합니다.
4. **데이터는 잃지 않되, 처리는 나중에 해도 됩니다.** 스풀에만 잘 쌓이면 나머지는 다시 돌릴 수 있습니다. 수집을 가장 먼저, 가장 단단하게 만듭니다.
5. **막히면 두 시간 안에 단순화합니다.** 기능을 줄이거나 수동으로 돌리는 쪽을 먼저 택합니다.

## 2. 문제와 성공 기준

MVP의 성공은 "8주 뒤에도 지난 작업을 다시 시작할 때 노트로 맥락을 되찾고 있는가"로 판단합니다.

**해결할 문제**

- AI 답변과 실제 바뀐 코드가 따로 놀아, 나중에 구현 과정을 이해하기 어렵습니다.
- 실패와 재시도 기록이 사라집니다.
- 왜 그렇게 결정했는지, 어디까지 했고 무엇이 남았는지 나중에 알기 어렵습니다.

| 지표 | MVP 목표 | 측정 방법 |
| --- | --- | --- |
| 활용도 (North Star) | 주 3개 이상 노트 승인, 4주 연속 | Notion Dev Notes의 Published 수 |
| 맥락 복구 | 작업을 다시 시작할 때 노트만 읽고 5분 안에 맥락 파악 | 자기 체감 (주간 회고에 기록) |
| 노트 품질 | 승인 전 수정이 노트당 5분 이내 | 자기 체감 (주간 회고에 기록) |
| 수집 안정성 | Hook 오류로 CLI가 멈춘 적 0회, 중복 저장 0건 | 워커 로그, DB UNIQUE 제약 |
| 근거성 | 노트의 모든 구현 주장에 근거 ID(`note_evidence`에 저장, v1.10부터 화면에는 안 보임) 또는 "추론" 표시 | 생성 시 스키마 검사 |

**주간 회고 (P1):** `vibelog week`는 로컬 DB만 읽어 한 주를 보여줍니다. Notion과 `claude -p`는 쓰지 않습니다. 승인 상태는 마지막 `vibelog note`/`vibelog sync`에서 Notion에서 가져온 값이라, 화면에 그 점을 적습니다. 자기 체감 지표는 기록하지 않습니다.

- 한 주는 로컬 시각 월요일부터 일요일까지입니다. 기본은 이번 주, `--last`는 지난 주입니다.
- 승인: 그 주에 만든 노트 중 Published 수와 목표(3). 승인한 뒤 보관한 노트도 셉니다. 최근 4주의 주별 승인 수와 목표를 연속으로 채운 주 수. 진행 중인 이번 주가 아직 목표에 못 미치면 연속 주 수는 지난 주부터 셉니다.
- 정리할 Draft: 주와 상관없이 Draft인 노트 전부(보관한 노트 제외, 9장), 오래된 순. 날짜, 프로젝트, 제목, Notion 링크(게시된 경우).
- 노트가 없는 세션: 그 주에 시작한 세션 중 세션 노트가 없는 것(보관한 노트도 노트가 있는 것으로 봄). 기본 `vibelog note`처럼 변경 파일 0개이고 턴이 3개 미만인 세션은 뺍니다. `vibelog note --session`에 쓸 세션 id를 보여줍니다.
- 미해결 트러블슈팅: 주와 상관없이 미해결인 항목 전부(다시 만든 노트에서 빠진 항목과 보관한 노트의 항목 제외).

## 3. MVP 범위

MVP는 "Claude Code 세션 하나가 근거 있는 Notion 노트 하나가 되는 것"까지입니다.

| 우선순위 | 포함 | 비고 |
| --- | --- | --- |
| P0 | Claude Code Hook 수집 → 스풀 → SQLite | 수집이 실제로 돌아야 나머지가 의미 있음 |
| P0 | Git 트리 스냅샷으로 턴별 diff 연결 | Claude의 Edit/Write 입력과 교차 확인 |
| P0 | `vibelog note` 명령으로 작업 단위 노트 생성 (`claude -p`) | 근거 ID와 "추론/미검증" 라벨 필수 |
| P0 | Notion에 Draft로 게시, Notion에서 승인 | 중복 없는 upsert, 재시도 큐 |
| P0 | 수집 일시정지, 제외 경로, 비밀정보 마스킹 | 보안은 나중으로 미루지 않음 |
| P1 | Codex CLI 수집 (Git diff 중심) | Claude 파이프라인이 안정된 뒤 |
| P1 | Antigravity CLI(agy) 수집 | 5장 Antigravity CLI (v1.11) |
| P1 | Troubleshooting DB, 오류 원인 추적 | 실패한 명령이 근거 (7장, 9장) |
| P1 | 트러블슈팅 검색 `vibelog search` | 로컬 DB만 읽음 (9장) |
| P1 | 주간 회고 `vibelog week` | 로컬 DB만 읽음 (2장) |
| P2 | Tree-sitter 구조 해설, 로컬 웹 UI | 필요성이 확인될 때만 |

**하지 않는 것:** 복습·퀴즈·개념 DB, 데스크톱 앱 패키징, 인스톨러, 아키텍처 그래프, 의미 검색, 클라우드 동기화, 팀 기능, 다른 OS 지원, 지난 세션 transcript 일괄 가져오기.

## 4. 아키텍처

Python 패키지 하나가 세 가지 방식으로 실행됩니다. CLI가 매번 부르는 `hook.py`, 상주하는 ingest 워커, 내가 치는 `vibelog` 명령입니다.

```text
[자동 · 코딩하는 동안 항상, 내 PC 안에서만]
CLI Hook (Claude Code·Codex) → hook.py (마스킹·Git 스냅샷) → spool/*.json → ingest 워커 (작업 스케줄러로 상주)
                                                                                   ↓
[수동 · 내가 명령할 때만 / * = 데이터가 밖으로 나가는 곳]                              ↓
*Notion Draft (내가 읽고 승인) ← *vibelog note (claude -p로 생성·검사) ← SQLite (원본 데이터)
     └──── vibelog sync: 승인 상태를 DB에 반영 ────→ SQLite
```

위쪽 줄은 사람이 신경 쓸 일이 없고, 밖으로 나가는 건 아래쪽 강조된 두 칸뿐입니다.

- **워커 실행:** Windows 작업 스케줄러에 "1분마다 `pythonw -m vibelog.ingest`"를 등록합니다(`vibelog install-hooks`가 함께 처리). 로그온 트리거는 관리자 권한이 필요해 쓰지 않습니다(2026-11-04 확인). 매번 스풀을 비우고 끝나므로 상주 프로세스가 없고, 실패해도 다음 분에 다시 실행됩니다. 꺼져 있어도 스풀에 쌓이므로 데이터는 안전하고, `vibelog note`와 `vibelog sync`도 시작할 때 스풀을 먼저 비웁니다.
- **트레이 아이콘·데스크톱 UI 없음:** 상태는 `vibelog doctor`, 검토는 Notion에서 합니다.
- **저장 위치:** `%LOCALAPPDATA%\VibeLog\` 아래에 `vibelog.db`, `spool\`, `tmp\`, `logs\`.

## 5. 수집: Claude Code와 Codex의 차이

두 도구는 Hook으로 잡을 수 있는 것이 다르기 때문에, 노트의 근거 수준도 다릅니다. Codex는 apply\_patch로 고친 파일만 패치가 Hook에 남고, 셸 명령으로 바꾼 파일은 Git diff가 유일한 코드 근거입니다.

| 항목 | Claude Code (P0) | Codex CLI (P1) |
| --- | --- | --- |
| 설정 파일 | `~/.claude/settings.json` hooks | `~/.codex/hooks.json` |
| 사용 이벤트 | SessionStart, UserPromptSubmit, PostToolUse, Stop, SessionEnd | SessionStart, UserPromptSubmit, PostToolUse, Stop, SessionEnd (0.167.0에서 `/quit` 시 `reason: "other"`로 옴. 안 오는 경우는 2시간 규칙으로 닫음) |
| 턴 식별 | `prompt_id` 제공 (UserPromptSubmit·PostToolUse·PostToolUseFailure·Stop·SessionEnd에 있음, SessionStart에는 없을 수 있음) → `external_turn_id`로 저장. 순서용 ordinal은 워커가 UserPromptSubmit마다 부여 | `turn_id` 제공 (UserPromptSubmit·PostToolUse·Stop에 있음, SessionStart에는 없음) → `external_turn_id`로 저장 |
| 파일 수정 근거 | PostToolUse의 Edit/Write/MultiEdit `tool_input` (변경 전후 문자열) + Git diff | PostToolUse `tool_name: "apply_patch"`의 `tool_input.command` (패치 전문: `*** Update File: <절대 경로>` 아래 ' '·'-'·'+' hunk 줄, `tool_response`는 `Exit code: 0 …`) + Git diff. 파일 수정이 셸 스크립트로 실행되면 PostToolUse `tool_name: "Bash"`의 명령으로만 남고 변경 전후 내용은 없음 (0.167.0에서 새 파일 생성은 `Set-Content` 셸 명령으로 실행됨. 실사용 샘플로 확인한 패치는 Update File뿐) |
| 명령 실행 근거 | PostToolUse Bash (테스트 로그 포함) | PostToolUse Bash. 단, 실패 이벤트가 없고 PostToolUse에 종료 코드가 없음(0.166.0에서는 실패 시 `tool_response`가 `""`, 0.167.0에서는 실패 출력이 그대로 들어옴). 종료 코드는 `transcript_path` JSONL의 `item.type: "CommandExecution"` 항목의 `exit_code`·`status`에서 읽고, 그 `id`가 Hook의 `tool_use_id`와 같음. 워커가 ingest 때 읽어 `events.exit_code`에 넣고, 못 읽으면 결과를 모르는 명령으로 보고 테스트 로그로 세지 않음 |
| AI 답변 | Stop의 `last_assistant_message` (설치 버전에서 확인 필요), 없으면 `transcript_path`의 JSONL에서 마지막 assistant 메시지 | Stop의 `last_assistant_message` |
| 근거 수준 | 높음 (Observed) | apply\_patch 변경은 Observed, 셸 명령 변경은 Correlated |

**Antigravity CLI (agy, P1, v1.11)** (agy 1.5.22 샘플(2026-12-03) `tests/fixtures/agy/`에서 확인. 공식 문서는 agy에 내장된 `builtin/skills/agy-customizations/docs/hooks.md`)

| 항목 | Antigravity CLI |
| --- | --- |
| 설정 파일 | `~/.gemini/config/hooks.json`의 이름 붙은 Hook `"vibelog"`. 다른 이름의 Hook(예: herdr)은 그대로 둠. `~/.gemini/antigravity-cli`가 있을 때만 등록 |
| 사용 이벤트 | SessionStart, PreInvocation, PostToolUse(`matcher: "*"`), Stop. PreToolUse·PostInvocation은 쓰지 않음 (Hook이 동기로 실행돼 그만큼 agy가 멈춤). SessionEnd가 없어 세션 종료는 2시간 규칙으로만 닫음 |
| Hook 입력 | camelCase. `conversationId`, `cwd`, `transcriptPath`, `lastUserInput`, `hookEventName`. hook.py가 마스킹 전에 Claude 형식으로 바꿔 스풀에 씀 (아래) |
| 턴 식별 | 턴 id가 없음. PreInvocation은 모델 호출마다 오고, 사용자 메시지 뒤 첫 호출만 `invocationNum: 0`. 이것을 UserPromptSubmit으로 보고 `prompt_id = "step-<initialNumSteps>"`로 새 턴을 만듦. `invocationNum`이 0이 아닌 PreInvocation은 hook.py가 바로 버림. PostToolUse·Stop은 세션의 마지막 턴에 붙임 |
| 파일 수정 근거 | PostToolUse `toolCall.args`: edit\_file(`Path`, `Target`, `Replacement`) → Edit, write\_file(`Path`, `Content`) → Write. write\_file의 `result`가 `Created file.`이면 새 파일 |
| 명령 실행 근거 | run\_command(`CommandLine`) → Bash. 실패해도 `error`는 비어 있고 종료 코드는 `result`의 `Command exited with code N.`에만 있음. 워커가 읽어 `events.exit_code`에 넣고, 없으면(백그라운드로 넘어간 명령 등) 결과를 모르는 명령으로 봄. `error`가 비어 있지 않은 도구 실행은 PostToolUseFailure |
| AI 답변 | Stop 입력에 없음. hook.py가 Stop 때 `transcriptPath`(`transcript_full.jsonl`)의 마지막 1MB에서 마지막 USER\_INPUT 뒤의 마지막 PLANNER\_RESPONSE `content`를 읽어 `last_assistant_message`로 넣음 (다른 줄은 저장하지 않음) |
| 근거 수준 | edit\_file·write\_file 변경은 Observed, 명령으로 바뀐 파일은 Correlated |

**hook.py의 agy 변환** (`--provider agy`): `conversationId` → `session_id`, `toolCall.name` → `tool_name`(edit\_file → Edit, write\_file → Write, run\_command → Bash, read\_file → Read, 나머지는 그대로), `toolCall.args` → `tool_input`(`Path` → `file_path`, `Target`/`Replacement` → `old_string`/`new_string`, `Content` → `content`, `CommandLine` → `command`, 나머지 키는 그대로), `toolCall.id` → `tool_use_id`, `result` → `tool_response`. 변환한 원래 키(`toolCall`, `result`, `lastUserInput`)는 빼고, 나머지 agy 필드는 그대로 둡니다. 그 뒤 제외 경로·마스킹·스냅샷은 Claude와 같습니다.

**agy 주의사항**

- Hook 명령은 `cmd /c`로 실행되고, 작업 디렉터리는 hooks.json이 있는 폴더입니다. agy가 명령 안의 따옴표를 `\"`로 바꿔 깨뜨리므로(2026-12-08 agy 1.5.25 확인) 따옴표를 쓰지 않습니다. 경로에 공백이 있으면 `cd /d <Python 폴더> && .\python.exe <hook.py> --provider agy`로 등록합니다.
- 문서상 Hook 출력은 stdout JSON이지만 비워도 진행됩니다(2026-12-03 확인). 그래서 Hook 스크립트 규칙 5(stdout 없음)는 agy에도 그대로입니다.
- 워크스페이스 `.agents/hooks.json`은 폴더 신뢰를 받아야 로드됩니다. VibeLog는 사용자 전체 hooks.json에 등록합니다.
- run\_command는 PowerShell을 거쳐 실행되는 것으로 보입니다. 샘플에서 `sys.exit(3)`이 `code 1`로 남았습니다. VibeLog는 agy가 남긴 값을 그대로 씁니다.

**Codex 주의사항** (codex-cli 0.166.0 M0 샘플, 0.167.0 재수집 샘플(2026-11-09) `tests/fixtures/codex/`에서 확인. transcript는 `item_completed`·`task_started`·`task_complete` 줄만 남긴 `transcript_*.jsonl`)

- Hook 명령은 PowerShell로 실행됩니다. `"C:/…/python.exe" "…"`처럼 따옴표로 시작하면 PowerShell 파서 오류로 Hook이 실패합니다. 공백 없는 경로를 따옴표 없이 쓰거나 앞에 `& `를 붙입니다.
- `hooks.json`을 바꾸면 Codex TUI에서 Hook 신뢰(review/trust)를 다시 받아야 실행됩니다.
- SessionEnd Hook timeout은 최대 3초로 제한됩니다.
- `tool_response`에 PowerShell 5.1 출력이 cp949로 깨진 문자열(mojibake)로 들어올 수 있습니다. `prompt`·`last_assistant_message`는 정상 UTF-8입니다.

**Hook 스크립트 규칙** (`vibelog-hook.py`, 두 도구 공용)

1. stdin JSON을 읽고, 1MB를 넘는 필드는 잘라냅니다.
2. 제외 경로와 기본 비밀정보 패턴을 마스킹합니다.
3. `spool/<provider>/<ULID>.json`에 임시 파일로 쓴 뒤 rename합니다(원자적 기록).
4. UserPromptSubmit과 Stop일 때만 Git 스냅샷을 뜬 트리 해시를 함께 기록합니다(6장).
5. stdout에 아무것도 출력하지 않고, 어떤 예외가 나도 exit 0으로 끝냅니다. 예외는 `spool/_errors.log`에만 남깁니다.
6. 목표 실행 시간은 300ms 이내입니다. Hook timeout은 5초로 설정합니다.

**중복 제거:** `provider + session_id + event_name + turn 식별자 + canonical JSON`의 SHA-256을 `source_fingerprint`로 저장하고 UNIQUE로 막습니다. 이벤트 순서는 시간이 아니라 ULID(수집 순서)로 정렬합니다.

**Stop은 턴 완료입니다.** 세션 종료는 SessionEnd입니다. SessionEnd가 오지 않은 세션은 마지막 이벤트 후 2시간이 지나면 종료로 간주합니다. 종료된 세션에 같은 `session_id`의 이벤트가 다시 오면 새 세션을 만들지 않고 기존 세션을 다시 엽니다(status=active, ended\_at 비움).

**세션을 옮기거나 이어할 때**

| 상황 | 처리 |
| --- | --- |
| `claude --resume` / `--continue`로 이어하기 | 같은 `session_id`이므로 기존 세션에 이어 붙임. 종료된 세션이면 다시 엽. 턴 ordinal은 마지막 번호 다음부터 이어감 |
| 세션 중 다른 폴더의 파일을 수정 | 세션은 시작한 프로젝트에 속하고, 스냅샷도 그 프로젝트만 찍음. 바깥 파일은 Claude Edit/Write `tool_input`만 근거로 저장하고 노트에 "프로젝트 밖 파일"로 표시. 제외 경로 규칙은 똑같이 적용 |
| 세션 중 `cwd`가 다른 등록 프로젝트로 바뀜 | 세션의 프로젝트는 바꾸지 않음. 이후 턴은 그대로 같은 세션에 기록하고 파일 변경은 위 규칙을 따름 |
| 다른 PC에서 작업 | 각 PC의 DB는 따로임. 승인된 노트만 Notion에서 공유됨. PC 간 동기화는 MVP 범위 밖 |
| 클라우드에서 도는 Claude Code 세션 | Hook이 내 PC에서 돌지 않으므로 수집되지 않음 |

## 6. Git 스냅샷과 변경 귀속

턴이 시작될 때와 끝날 때 워킹 트리 전체를 Git 트리 객체로 저장하고, 두 트리를 비교해 턴별 diff를 얻습니다. 사용자의 staging 영역과 브랜치는 절대 건드리지 않습니다.

**스냅샷 방법** (UserPromptSubmit과 Stop에서 실행)

```bash
# 임시 인덱스를 써서 사용자의 .git/index를 건드리지 않음
set GIT_INDEX_FILE=%VIBELOG_HOME%\tmp\idx-<ULID>
git read-tree HEAD
git add -A        # .gitignore 존중, 미추적 파일 포함
git write-tree    # → 트리 해시를 이벤트에 기록
# 임시 인덱스 파일 삭제
```

비교는 워커가 `git diff --stat --patch <시작 트리> <종료 트리>`로 합니다. `git stash create`는 미추적 파일을 빼먹어 쓰지 않습니다. 트리 객체는 참조가 없어 `git gc`가 지울 수 있으므로, 워커는 diff를 뽑는 즉시 patch를 DB에 저장합니다.

**귀속 등급**

| 등급 | 조건 | 노트 표기 |
| --- | --- | --- |
| Observed | diff의 변경이 같은 턴 Claude Edit/Write `tool_input` 또는 Codex apply\_patch 패치와 일치 | "AI가 수정" |
| Correlated | 턴 안에서 바뀌었지만 도구 입력으로 확인 불가 (셸 명령으로 생성·수정된 파일) | "이 작업 중 변경" |
| Uncertain | 같은 리포에 동시 세션이 있거나, 턴 사이에 내가 직접 고친 흔적 | "관련 추정" |

**예외 처리**

- **턴 사이의 직접 수정:** 이전 턴의 종료 트리와 다음 턴의 시작 트리가 다르면 그 차이는 "사용자 수정"으로 따로 기록하고 AI 변경에 섞지 않습니다.
- **큰 리포:** `git add -A`가 2초를 넘으면 그 프로젝트는 스냅샷을 끄고 Claude `tool_input`만 근거로 씁니다. 실제 컨텍스트에서 측정한 뒤 결정합니다.
- **Git이 아닌 폴더:** 스냅샷 없이 수집만 합니다. 노트에는 "코드 근거 제한"으로 표시합니다.
- **git add/commit/stash는 실행하지 않습니다.** 임시 인덱스에 대한 add만 사용합니다.

## 7. 노트 단위와 AI 생성 파이프라인

노트 하나는 "하나의 작업"이고, 내가 `vibelog note` 명령으로 범위를 정해 만듭니다. 생성은 `claude -p` 헤드리스 모드가 맡습니다.

**노트 범위 지정**

| 명령 | 범위 | 쓸 때 |
| --- | --- | --- |
| `vibelog note` | 오늘 끝난 세션 중 노트가 없는 것을 골라 세션당 1개 | 하루 마무리 (기본) |
| `vibelog note --session <id>` | 지정 세션 전체 | 특정 작업 복기 |
| `vibelog note --commit <sha>` | 그 커밋에 들어간 파일을 바꾼 턴들 | 기능 하나 완성 후 |
| `vibelog note --since 2h` | 최근 2시간의 턴 | 짧은 작업 |

변경 파일이 0개이고 턴이 3개 미만인 세션은 기본 모드에서 건너뜁니다(질문만 한 세션). 건너뛴 목록은 출력만 합니다.

**노트 뒤에 늘어난 턴 (P1, v1.12):** 세션 노트는 생성에 성공할 때 자료에 넣은 턴 id를 `scope_json.turn_ids`에 저장합니다. 그 세션에 이 목록에 없는 턴이 생기면 `vibelog sessions`의 노트 칸에 `draft +3 (변경 1)`처럼 새 턴 수와, 그 턴들에서 AI가 바꾼 파일 변경 수(`user` 귀속 제외, 0이면 생략)를 붙입니다. 질문만 한 턴도 셉니다. 진행 중인 세션도 같습니다. `--commit`·`--since` 노트는 범위가 고정이라 해당하지 않습니다. 다시 만들기는 내가 `vibelog note --session <id>`로 합니다(Published는 `--force`, 9장). 기본 `vibelog note`는 노트가 있는 세션을 계속 건너뜁니다.

**파이프라인**

1. **자료 모으기:** 범위 안 턴의 질문, AI 답변 요약, 변경 파일 diff, Bash 실행 결과(테스트 로그)를 모읍니다. 항목마다 `E12`, `F3` 같은 근거 ID를 붙입니다.
2. **거르기:** 제외 경로 파일을 빼고 비밀정보를 마스킹합니다. diff가 총 60KB를 넘으면 파일별 stat만 넣고 핵심 파일 3개만 전문을 넣습니다(v1.10에서 5개 → 3개). 변경 파일 표는 파일마다 한 줄이고, 여러 턴에서 고친 파일은 턴과 +/-를 합칩니다. AI 답변은 1,000자까지 넣습니다.
   - **명령 (v1.10):** 자료에는 명령의 첫 줄만 200자까지 넣고, 성공한 일반 명령의 출력은 넣지 않습니다. 실패한 명령과 테스트의 출력은 트러블슈팅과 검증에 쓰므로 그대로 넣습니다.
   - **크기 상한 (v1.10):** 지시문과 자료를 합쳐 300KB를 넘으면 `claude -p`를 부르지 않습니다. "자료 N KB가 기준 300KB를 넘어 만들지 않았습니다"를 건너뜀으로 알리고, 같은 명령에 `--allow-large`를 붙여야 만듭니다. 내용이 아직 없는 새 노트 행은 지워서 다음 실행의 실패 재시도 대상으로 남기지 않고, 이미 있는 노트는 그대로 둡니다.
3. **프롬프트 파일 작성:** `tmp/note-<id>/context.md`에 자료를, `prompt.md`에 지시문과 출력 JSON 스키마를 씁니다.
   - **사용량 (P1, v1.13):** `claude -p` 결과 JSON을 받을 때마다 사용량 항목(`usage`, `modelUsage`, `total_cost_usd`, `duration_ms`, `duration_api_ms`, `num_turns`, `subtype`, `is_error`, `stop_reason`)만 골라 `tmp/note-<id>/usage.json`의 목록에 한 항목씩 씁니다. 재시도도 한 항목이고, 노트 생성에 실패해도 받은 결과는 씁니다. 노트 텍스트(`result`)와 그 밖의 키는 넣지 않습니다. 파일은 생성할 때마다 새로 쓰므로 마지막 실행만 남고, `context.md`처럼 30일 뒤 지워집니다. 크기 상한으로 `claude -p`를 부르지 않았으면 지난 실행의 파일도 지웁니다(새 `context.md`와 짝이 맞지 않음). `total_cost_usd`는 API 정가 기준 환산값이라 구독 요금과 다릅니다.
4. **생성:** 해당 프로젝트 루트에서 `claude -p` 을 읽기 전용 도구만 허용해 실행합니다(`--model sonnet`, `--allowedTools "Read,Grep,Glob"`, `--output-format json`). 필요하면 주변 코드를 직접 읽어 구조를 설명합니다.
5. **검사:** Pydantic으로 스키마를 검증합니다. `evidence_refs`가 없거나 존재하지 않는 ID를 가리키는 주장은 "추론"으로 바꿉니다. 테스트 로그가 없으면 검증 항목을 "미실행"으로 강제합니다. 질문이 있는 범위인데 `prompt_review`가 없으면 실패입니다(v1.14, 예전 노트를 읽을 때는 없어도 됨). 실패하면 1회 재시도합니다.
   - **재시도 (P1, v1.14):** JSON 문법만 깨졌으면 자료를 다시 보내지 않고 깨진 출력(마스킹 후)과 스키마만 보내 문법을 고치게 합니다. 그 밖의 실패는 자료 전체에 거절 이유를 붙여 분량을 줄이지 말고 다시 쓰게 합니다. 어느 쪽이든 재시도는 1회이고 결과는 같은 검사를 받습니다.
   - **거절 기록 (P1, v1.14):** 거절될 때마다 이유(`error`)와 출력(`output`, 출력을 못 받았으면 null)을 마스킹해 `tmp/note-<id>/rejected.json` 목록에 남깁니다. `usage.json`처럼 생성할 때마다 새로 쓰고 30일 뒤 지워집니다.
6. **저장과 게시:** DB에 저장하고 Notion에 Draft로 올립니다.

**출력 JSON 필드:** `title`, `goal`, `summary`, `timeline[]`(작업 흐름: 시간순 단계), `changes[]`(파일, 무엇을, 왜), `architecture`, `key_code[]`, `decisions[]`(결정, 이유, 버린 대안), `mistakes[]`(시도와 실패), `troubleshooting[]`(트러블슈팅), `verification`(실행/미실행/실패), `next_steps[]`(남은 일), `prompt_review`(프롬프트 점수), 각 주장마다 `evidence_refs[]`.

**트러블슈팅 (P1):** 자료의 실패한 명령(`명령 · 실패`) 가운데 원인을 찾아 고친, 또는 아직 못 고친 문제를 항목으로 씁니다. 파일이 없어 `ls`가 실패한 것처럼 작업에 영향이 없던 실패는 넣지 않습니다. 명령이 아닌 실패(되돌린 설계, 버린 접근)는 계속 `mistakes`에 씁니다.

- 항목 필드: `title`(오류 한 줄 요약), `symptom`(증상), `cause`(원인), `resolution`(해결, 못 풀었으면 빈 문자열), `failure_refs[]`(그 실패 명령의 `E` ID), `fixed_refs[]`(고친 뒤 성공한 명령의 `E` ID), `evidence_refs[]`(원인·해결 설명의 근거).
- 검사: `failure_refs`에 자료의 실패 명령이 하나도 없으면 항목을 버립니다(근거가 실패 명령이 아닌 항목은 트러블슈팅이 아님). `evidence_refs` 규칙은 다른 주장과 같아 근거 없는 원인 설명은 "추론"입니다.
- 상태: `fixed_refs`에 마지막 실패보다 뒤에 성공한 명령이 있을 때만 "해결", 아니면 "미해결"입니다. AI가 해결했다고 써도 성공 명령 근거가 없으면 "미해결"입니다(검증 규칙과 같음).
- 항목에는 실패 명령과 오류 출력 앞부분(마스킹 후, 제외 경로를 다룬 명령이면 생략)을 VibeLog가 그대로 붙입니다. 명령 출력의 터미널 색상 코드(ANSI)는 자료에 넣기 전에 지웁니다.

**프롬프트 점수:** 범위 안 내 질문 전체를 노트당 점수 1개로 채점합니다. 고정 루브릭 5항목, 항목당 0~20점: 목표 명확성, 맥락·제약 제공, 범위 적절성, 완료 기준, 재지시 적음(같은 요청을 고쳐 다시 말한 횟수가 적을수록 높음). 총점은 모델이 아니라 VibeLog가 항목 점수(0~20으로 자름)를 더해 계산하고, 빠진 항목은 0점입니다. 피드백은 잘한 점, 개선할 점(문제와 고친 방법), 다시 쓴 예시 프롬프트 1개입니다. 항목 평가와 피드백에도 근거 ID(해당 질문의 `E` ID)를 붙이고, 없으면 "추론"입니다. 질문이 없는 범위는 채점하지 않습니다.

**대비책:** `claude -p`가 쓸 수 없거나 사용량 한도에 걸리면 큐에 남겨 두었다가 다음 실행 때 처리합니다. 다른 LLM API 연동은 MVP에 넣지 않습니다.

**재귀 수집 방지:** `claude -p`도 Hook을 발동시킵니다. 노트 생성 시 `VIBELOG_DISABLE=1` 환경 변수를 넣어 실행하고, Hook은 이 변수가 있으면 즉시 exit 0합니다.

**금지:** AI 출력으로 검증 성공을 만들어내지 않습니다. 프로젝트 전체 소스나 `.env`를 프롬프트에 넣지 않습니다.

## 8. 데이터베이스 스키마

SQLite 파일 하나(`%LOCALAPPDATA%\VibeLog\vibelog.db`)가 원본이고 Notion은 파생본입니다. WAL 모드와 `foreign_keys=ON`을 쓰고, ID는 모두 ULID 문자열입니다. v1.0의 13개 테이블을 MVP에서는 연결 테이블을 포함해 7개로 줄였습니다.

| 테이블 | 핵심 컬럼 | 제약 |
| --- | --- | --- |
| projects | id, root\_path, repo\_fingerprint, name, capture\_enabled, snapshot\_enabled | root\_path UNIQUE, repo\_fingerprint 인덱스 |
| sessions | id, project\_id, provider, external\_session\_id, started\_at, ended\_at, status | (provider, external\_session\_id) UNIQUE |
| turns | id, session\_id, ordinal, external\_turn\_id, prompt\_text, assistant\_text, tree\_before, tree\_after, status | (session\_id, ordinal) UNIQUE |
| events | id, session\_id, turn\_id, event\_name, tool\_name, payload\_json, source\_fingerprint, received\_at, exit\_code | source\_fingerprint UNIQUE. exit\_code는 Codex(transcript)·agy(`result` 문구)에서 읽은 명령 종료 코드, 모르면 NULL |
| file\_changes | id, turn\_id, path, change\_type, patch, attribution(observed/correlated/uncertain/user) |  |
| notes | id, project\_id, scope\_json(세션 노트의 turn\_ids는 마지막으로 생성에 성공한 자료의 턴), body\_json, title(Notion에서 고친 제목, NULL이면 AI 제목), status(pending/draft/published), archived(0/1), notion\_page\_id, content\_hash, created\_at | notion\_page\_id UNIQUE |
| note\_evidence | note\_id, ref\_id, ref\_type(event/file\_change), claim |  |
| troubleshooting | id, note\_id, project\_id, position, status(해결/미해결), body\_json, content\_hash, notion\_page\_id, removed | (note\_id, position) UNIQUE, notion\_page\_id UNIQUE. P1 |

**프로젝트 식별 (폴더를 옮겨도 같은 프로젝트로):** `repo_fingerprint`는 `git rev-list --max-parents=0 HEAD`로 얻은 첫 커밋 해시입니다(여러 개면 정렬 후 첫 번째). 커밋이 없거나 Git이 아니면 NULL입니다.

- `vibelog add <경로>` 때 같은 fingerprint의 프로젝트가 있고 그 기존 경로가 더 이상 없으면 "기존 프로젝트 이동으로 연결할까요?"라고 묻고, 예면 `root_path`만 갱신합니다. 세션·노트·Notion 페이지는 그대로 이어집니다.
- 기존 경로가 아직 있으면 같은 리포의 복제본(clone, worktree)으로 보고 별도 프로젝트로 등록합니다.
- `vibelog move <이전 경로> <새 경로>`로 수동 연결도 할 수 있습니다(Git이 아닌 폴더용).
- Hook은 미등록 경로의 이벤트를 버리므로, 폴더를 옮긴 뒤 다시 `add`하기 전까지는 수집되지 않습니다. `vibelog doctor`가 "최근 버려진 이벤트가 있는 미등록 폴더"를 알려줍니다.

동기화 재시도는 별도 테이블 없이 `notes.status`와 `sync_error`, `sync_attempts` 컬럼으로 처리합니다. `synced_hash`는 끝까지 올린 `content_hash`로, 값이 다르면 다음 게시 대상입니다. 게시 대상을 고르는 데만 쓰고 충돌 판단에는 쓰지 않습니다.

**나중에 추가할 테이블:** code\_symbols(P2). 마이그레이션은 `PRAGMA user_version` + 번호붙은 SQL 파일로 관리합니다(Alembic 같은 도구 불필요).

**보존 기간:** events.payload\_json은 90일 뒤 삭제합니다. 턴, 파일 변경, 노트는 계속 보관합니다. 워커가 하루 한 번 이 정리를 하고, 함께 30일 지난 `tmp/note-*` 폴더를 지웁니다. 90일이 지난 세션은 명령 기록이 없어 노트를 다시 만들면 검증이 "미실행"이 될 수 있습니다.

## 9. Notion 개발 기록 허브와 동기화

Notion은 검토 화면입니다. 노트는 Draft로 올라가고, 내가 Notion에서 읽고 고친 뒤 Status를 Published로 바꾸면 승인됩니다.

**데이터 소스 ("VibeLog 개발 기록" 페이지 아래 2개)**

| DB | 속성 |
| --- | --- |
| Projects | Name(title), Language(multi\_select), Last Note(date) |
| Dev Notes | Title(title), Project(relation), Tool(select: Claude/Codex/Antigravity), Status(select: Draft/Published/Archived), Verification(select: 실행/미실행/실패), Created(date), VibeLog ID(rich\_text) |

| Troubleshooting (P1) | Title(title), Project(relation), Dev Note(relation), Status(select: 해결/미해결), Created(date), VibeLog ID(rich\_text) |

**Troubleshooting 동기화 (P1):** 노트를 게시한 뒤 그 노트의 항목을 올립니다(Dev Note 관계에 노트 페이지가 필요). 생성·고아 조회·재시도는 노트와 같습니다. 페이지 본문도 "내 메모" + 토글 구성이고 토글 안만 교체합니다. 항목은 노트에서 파생된 값이라 Status도 갱신 때 덮어씁니다. 노트를 다시 만들어 항목이 줄면 남은 항목의 페이지는 다음 게시 때 휴지통으로 보냅니다. `notion-setup`을 v1.5 전에 했다면 다음 게시 때 허브 아래에 Troubleshooting DB를 만듭니다.

**트러블슈팅 검색 (P1):** `vibelog search <검색어…>`는 로컬 troubleshooting 테이블에서 항목을 찾습니다. Notion과 `claude -p`는 쓰지 않습니다.

- 검색 대상: 제목, 증상, 원인, 해결, 상태(해결/미해결), 실패 명령과 오류 출력. 검색어가 여러 개면 모두 들어간 항목만(AND), 대소문자 구분 없이 찾습니다. 색상 코드와, 복사하면서 남은 잔해(`[2m`, `[22`)는 검색어와 저장된 글 양쪽에서 무시합니다.
- 다시 만든 노트에서 빠진 항목(removed)은 찾지 않습니다.
- 결과는 최신순으로 `--limit`개(기본 10)까지: 날짜, 프로젝트, 상태, 제목, 원인, 해결, 노트 제목, Notion 링크(게시된 경우). `--project`로 프로젝트 이름을 거릅니다.

**노트 본문 구성** (위에서 아래로)

1. 내 메모 (빈 영역, 내가 쓰는 곳)
2. 토글 "AI 노트 · VibeLog 자동 생성": 요약 → 내가 한 질문 → 작업 흐름 → 변경 파일 → 구조와 데이터 흐름 → 핵심 코드 → 결정과 이유 → 시도와 실패 → 트러블슈팅 → 검증 → 남은 일 → 프롬프트 점수. 근거 ID와 근거 목록은 보여주지 않습니다(v1.10). 근거가 없는 주장에만 "추론"이 붙습니다. Troubleshooting 페이지도 같습니다

**동기화 규칙**

- **생성:** `notion_page_id`가 없으면 페이지를 만들고 즉시 DB에 저장합니다. 만들기 전에 VibeLog ID로 Notion을 조회해, 중간에 죽어서 생긴 고아 페이지가 있으면 그것을 쓰니다.
- **갱신:** 토글 블록 안만 교체합니다. "내 메모"와 속성 중 Status는 절대 덮어쓰지 않습니다. 해시 비교나 버전 충돌 로직은 두지 않습니다.
- **보관 (P1):** `vibelog sync`는 Dev Notes에서 Status가 Archived인 노트와, 페이지가 휴지통에 있거나 없어진 노트를 `archived=1`로 표시합니다. `status`(draft/published)는 바꾸지 않습니다. Status를 Draft나 Published로 되돌리거나 휴지통에서 복원하면 다음 `sync`가 보관을 풉니다. 휴지통 여부는 조회 결과에 없는 노트의 페이지를 하나씩 확인해 알아내며, 이미 보관으로 표시한 노트는 다시 확인하지 않습니다. 게시하다가 페이지가 휴지통에 있는 것을 알게 됐을 때도 보관으로 표시합니다. 보관한 노트는 `vibelog sessions`에 `archived`로 나오고, `vibelog search`는 그 항목도 계속 찾습니다(지난 해결책은 여전히 쓸모가 있음).
- **제목 (P1):** `vibelog sync`와 재생성 전 상태 가져오기는 Dev Notes의 Title이 VibeLog가 보낸 값과 다르면 내가 고친 것으로 보고 `notes.title`에 저장합니다. 이후 게시·갱신은 그 제목을 Title에 보내므로 재생성해도 AI 제목으로 돌아가지 않습니다. `vibelog sessions`, `vibelog week`, `vibelog search`도 고친 제목을 보여줍니다. 로컬 Markdown 파일(`notes/<id>.md`)은 AI가 만든 그대로 둡니다.
- **내가 토글 안을 고쳤다면:** 재생성은 명령에 `--force`를 붙였을 때만 합니다. 기본은 Published 노트를 다시 쓰지 않는 것입니다.
- **오류:** 429·529는 `Retry-After`만큼 기다린 뒤, 5xx와 네트워크 오류는 지수 백오프로 최대 5회 재시도합니다. 단, 페이지 생성과 블록 추가는 실패 응답을 받아도 저장됐을 수 있어 5xx와 응답 유실 때 그 자리에서 다시 보내지 않고, 다음 실행의 조회·재작성에 맡깁니다(중복 방지). 그 뒤에도 실패하면 `sync_error`에 남기고 다음 실행에서 다시 시도합니다. 요청은 초당 평균 3회 이하로 맞춥니다.
- **API 버전:** `Notion-Version: 2026-03-11`. database\_id와 data\_source\_id를 구분하고, 삭제 여부는 `in_trash` 필드를 씁니다.

## 10. 보안·프라이버시

데이터는 기본적으로 내 PC에만 있고, 밖으로 나가는 길은 두 개뿐입니다. 노트 생성 때의 `claude -p`(Anthropic)와 Draft 게시 때의 Notion입니다.

- **출구 2개는 모두 내가 명령을 실행할 때만 열립니다.** 워커의 자동 실행은 수집과 DB 저장까지만 합니다.
- **기본 제외 경로:** `.git/`, `node_modules/`, `.venv/`, `venv/`, `dist/`, `build/`, `.next/`, `__pycache__/`, `.env*`, `*.pem`, `*.key`, `*.pfx`, `id_rsa*`, `*.sqlite`, `secrets.*`. 프로젝트 루트의 `.vibelogignore`로 추가합니다.
- **마스킹:** AWS/GCP/OpenAI/Anthropic/GitHub/Notion 토큰 패턴, `password=`·`secret=` 형태의 할당, 길이 32자 이상의 고엔트로피 문자열을 `[REDACTED]`로 바꿉니다. Hook 단계(저장 전)와 노트 생성 단계(전송 전) 두 번 적용합니다.
- **게시 전 확인:** Notion에는 Draft로만 올라가고 하나의 허브 페이지에만 공유됩니다. 허브는 공개 링크를 만들지 않습니다.
- **토큰 보관:** Notion 토큰은 `vibelog notion-setup <허브 페이지 URL>`로 입력받아 Windows 자격 증명 관리자(`keyring` 패키지)에 둡니다. 허브와 data source ID만 `notion.json`에 둡니다. Claude 인증은 Claude Code가 이미 관리하므로 VibeLog는 다루지 않습니다.
- **통제 명령:** `vibelog pause [프로젝트]`, `vibelog resume`, `vibelog forget --session <id>`(DB와 스풀에서 삭제, Notion 페이지는 휴지통으로), `vibelog export`(JSON). 회사 코드처럼 민감한 프로젝트는 `capture_enabled=0`으로 등록해 아예 수집하지 않습니다.
- **기본값은 등록한 프로젝트만 수집입니다.** `vibelog add <경로>`로 등록하지 않은 폴더의 이벤트는 Hook이 바로 버립니다.

## 11. 개발 일정

주 8\~10시간 기준으로 MVP는 8주, Codex까지 10주입니다. 핵심은 2주차 끝부터 수집을 실제 프로젝트에 켜 두는 것입니다. 그래야 M3에서 노트를 만들 때 진짜 데이터가 있습니다.

```text
주차        0   1   2   3   4   5   6   7   8   9   10
M0 착수 전  ◆
M1 수집     [=======]                                   ← 2주차 끝부터 실제 프로젝트에 켜 둠
M2 Git              [===]
M3 노트                 [=======]
M4 Notion                       [=======]
M5 안정화                               [===]
P1 Codex                                    [- - - -]  (MVP 이후)
```

| 단계 | 할 일 | 완료 기준 |
| --- | --- | --- |
| M0 착수 전 확인 | 14장 체크리스트, fixture 수집 | 두 CLI의 실제 Hook 입력 샘플이 `tests/fixtures/`에 있음 |
| M1 Claude 수집 | `hook.py`, 스풀, ingest, DB, `install-hooks`, `add`, `pause`, `doctor` | 실제 세션 하루치가 턴 단위로 DB에 쌓이고 중복 0건 |
| M2 Git 스냅샷 | `snapshot.py`, diff 귀속, 사용자 수정 분리 | 12장의 Git 관련 테스트 통과, 내 `git status`가 오염되지 않음 |
| M3 노트 생성 | `note.py`, 프롬프트, Pydantic 검사, 로컬 Markdown 출력 | 지난 2주 세션 중 5개를 노트로 만들어 보고, 3개 이상이 "노트만 읽고 그 작업의 맥락을 파악할 수 있다" |
| M4 Notion | `notion.py`, 2개 DB 자동 생성, upsert, `sync` | 노트 게시→승인까지 한 바퀴, 중복 페이지 0 |
| M5 안정화 | 마스킹 강화, 재부팅 복구, 버그 수정, 데이터 정리(보존 기간, `forget`, `export`) | 12장 전체 통과, 1주일 동안 손 안 대고 수집 유지 |
| P1 Codex 수집 | `providers/codex.py`, turn\_id 매핑 | Codex 세션이 같은 노트 흐름으로 나옴 (근거 수준 Correlated) |
| P1 트러블슈팅 검색 | `vibelog search` | 실사용 DB에서 지난 오류 메시지로 항목을 찾아 원인·해결을 봄 |
| P1 주간 회고 | `vibelog week` | 실제 주간 회고 한 번을 `vibelog week` 화면으로 진행함 |
| P1 Troubleshooting | 노트 스키마 `troubleshooting[]`, troubleshooting 테이블, Notion Troubleshooting DB | 실사용 세션의 실패 명령이 Troubleshooting 페이지로 게시되고, 증상·원인·해결이 근거와 함께 남음 |
| P1 Antigravity 수집 | `hook.py --provider agy` 변환, `providers/agy.py`, install-hooks·doctor | 실사용 agy 세션이 "도구 Antigravity" 노트로 나오고, edit\_file로 고친 파일이 Observed |

한 단계가 계획보다 1주 넘게 밀리면 일정을 미루지 않고 그 단계의 범위를 줄입니다. 예를 들어 M4가 밀리면 DB 자동 생성을 빼고 Notion에서 수동으로 만듭니다.

## 12. 인수 테스트

아래 항목은 pytest로 자동화합니다. 입력은 실제 Hook에서 저장한 fixture JSON을 씁니다. 자동화가 어려운 항목(M)만 수동으로 확인합니다.

- [x] 같은 Hook 이벤트를 3번 스풀에 넣어도 DB에는 1건만 저장된다.
- [x] Hook 스크립트가 예외를 던져도(DB 잠김, 디스크 쓰기 실패) exit 0이고 stdout이 비어 있다.
- [x] Hook 실행 시간이 fixture 리포(파일 500개)에서 300ms 이내다.
- [x] Stop은 턴 완료로, SessionEnd는 세션 종료로 처리된다.
- [x] 스냅샷 후 사용자의 `git status`와 staging 영역이 그대로다.
- [x] 신규 미추적 파일 추가를 턴 diff에서 감지한다.
- [x] 턴 사이에 내가 직접 고친 파일은 attribution=user로 기록되고 AI 변경에 섞이지 않는다.
- [x] Claude Edit `tool_input`과 일치하는 변경은 observed, Bash로 생긴 변경은 correlated로 분류된다.
- [x] `.env` 내용과 토큰 패턴이 프롬프트 파일과 Notion 페이지에 없다.
- [x] AI가 "테스트 통과"라고 써도 테스트 로그가 없으면 verification=미실행이다.
- [x] 근거 ID가 없는 주장은 "추론"으로 표시된다.
- [x] 노트에 작업 흐름, 결정과 이유, 남은 일이 들어가고, 근거 없는 결정도 "추론"으로 표시된다.
- [x] 노트에 프롬프트 점수가 들어가고, 총점은 루브릭 5항목 점수(0~20으로 자름)의 합이며, 근거 없는 피드백은 "추론"으로 표시된다.
- [x] 90일이 지난 이벤트의 `payload_json`은 비워지고 턴, 파일 변경, 노트는 남는다.
- [x] `vibelog forget --session`이 그 세션을 DB와 스풀에서 지우고, `vibelog export`가 남은 데이터를 JSON으로 내보낸다.
- [x] `VIBELOG_DISABLE=1`로 실행한 `claude -p` 세션은 수집되지 않는다.
- [x] 같은 노트를 두 번 게시해도 Notion 페이지는 1개다. 생성 직후 프로세스를 죽여도 중복이 생기지 않는다.
- [x] 갱신 시 "내 메모" 영역과 Status 속성이 보존된다.
- [x] 일시정지한 프로젝트와 미등록 폴더의 이벤트는 스풀에 쌓이지 않는다.
- [x] (M) 인터넷을 끊고 코딩해도 수집은 유지되고, 연결 후 `vibelog sync`로 밀린 게시가 끝난다.
- [x] (M) PC 재부팅 후 워커가 자동 실행되어 쌓인 스풀을 처리한다.
- [x] 종료된 세션을 `--resume`으로 이어하면 새 세션이 아니라 기존 세션이 다시 열리고, 턴 번호가 이어진다.
- [x] 프로젝트 폴더를 옮긴 뒤 `vibelog add`하면 기존 프로젝트에 연결되고, 이전 노트의 Notion 페이지가 중복 생성되지 않는다.
- [x] 프로젝트 밖 파일 수정은 스냅샷 diff가 아니라 `tool_input` 근거로만 저장되고, 제외 경로면 저장되지 않는다.
- [x] (P1) 실패한 명령을 근거로 한 트러블슈팅 항목이 노트와 troubleshooting 테이블에 저장되고, 실패 명령과 오류 출력이 함께 남는다.
- [x] (P1) 실패한 명령을 가리키지 않는 트러블슈팅 항목은 저장되지 않는다.
- [x] (P1) 마지막 실패 뒤에 성공한 명령 근거가 없으면 AI가 해결했다고 써도 상태는 "미해결"이고, 근거 없는 원인 설명은 "추론"으로 표시된다.
- [x] (P1) 제외 경로를 다룬 실패 명령의 출력은 항목에 들어가지 않는다.
- [x] (P1) 항목이 Troubleshooting DB에 Dev Note·Project 관계로 게시되고, 두 번 게시해도 페이지는 항목당 1개다.
- [x] (P1) DB 2개로 설정된 기존 허브에서 게시하면 Troubleshooting DB가 만들어진다.
- [x] (P1) 노트를 다시 만들어 항목이 줄면 남은 항목의 페이지는 휴지통으로 가고, `forget`은 항목 페이지도 휴지통으로 보낸다.
- [x] (P1) `vibelog search`가 오류 출력에만 있는 문구로도 항목을 찾고, 여러 검색어는 모두 들어간 항목만 대소문자 구분 없이 찾는다.
- [x] (P1) `vibelog search` 결과는 최신순이고 `--project`, `--limit`을 따르며, 다시 만든 노트에서 빠진 항목은 나오지 않는다.
- [x] (P1) `vibelog search`는 Notion 설정 없이 동작하고 외부로 요청을 보내지 않는다.
- [x] (P1) 명령 출력의 색상 코드는 자료·항목에 남지 않고, 색상 코드 잔해가 섞인 검색어(`Error: [2mexpect([2`)로도 항목을 찾는다.
- [x] (P1) `vibelog week`는 월~일 주마다 그 주에 만든 노트 중 Published 수를 세고, 최근 4주 승인 수와 목표 연속 달성 주 수를 보여준다. `--last`는 지난 주를 본다.
- [x] (P1) `vibelog week`는 Draft 노트 전부와 미해결 트러블슈팅 전부를 보여주고, Published 노트와 해결·빠진 항목은 보여주지 않는다.
- [x] (P1) `vibelog week`는 그 주에 시작한 세션 중 노트가 없는 것을 보여주고, 변경 파일 0개이고 턴 3개 미만인 세션은 뺀다.
- [x] (P1) `vibelog week`는 Notion 설정 없이 동작하고 외부로 요청을 보내지 않는다.
- [x] (P1) `vibelog sync`는 Notion에서 Status가 Archived이거나 페이지가 휴지통에 있는 노트를 보관으로 표시하고, 되돌리면 보관을 푼다. 승인 상태(draft/published)는 바꾸지 않는다.
- [x] (P1) 보관한 노트는 `vibelog week`의 정리할 Draft에, 그 노트의 항목은 미해결 트러블슈팅에 나오지 않는다. 그 세션은 노트가 없는 세션에도 나오지 않는다.
- [x] (P1) 이미 보관으로 표시한 노트는 다음 `sync`에서 Notion 페이지를 다시 조회하지 않는다.
- [x] (P1) Notion에서 고친 노트 제목은 `vibelog sync`가 로컬에 저장하고, 노트를 `--force`로 다시 만들어도 Title이 고친 제목으로 남는다.
- [x] 노트와 Troubleshooting 페이지에 근거 ID와 근거 목록이 보이지 않고, 근거 없는 주장의 "추론" 표시는 남는다. (v1.10)
- [x] 노트는 `--model sonnet`으로 만들고, 자료의 명령은 첫 줄만, 성공한 일반 명령의 출력은 빠지며 실패·테스트 출력은 남는다. (v1.10)
- [x] 같은 파일을 여러 턴에서 고치면 자료의 변경 파일 표에 한 줄로 합쳐지고, diff가 60KB를 넘으면 큰 파일 3개만 전문이 들어간다. (v1.10)
- [x] 자료가 300KB를 넘으면 `claude -p`를 부르지 않고, 새 노트 행을 남기지 않으며, 기존 노트는 바꾸지 않는다. `--allow-large`면 만든다. (v1.10)
- [x] (P1) `vibelog sessions`는 마지막 활동 시각으로 보여주고 정렬한다. 오래전에 시작한 세션을 이어서 작업하면 맨 위에 오늘 날짜로 나온다.
- [x] (P1) agy Hook 입력이 Claude 형식으로 스풀에 쓰이고, stdout은 비어 있으며, `invocationNum`이 0이 아닌 PreInvocation은 버려진다. (v1.11)
- [x] (P1) agy 세션은 사용자 메시지마다 턴 하나가 되고, 도구 실행·Stop이 그 턴에 붙으며, 같은 이벤트를 3번 넣어도 1건이다. 답변은 transcript의 마지막 응답이다. (v1.11)
- [x] (P1) agy edit\_file·write\_file로 바뀐 파일은 Observed, 명령으로 바뀐 파일은 Correlated다. (v1.11)
- [x] (P1) agy 명령의 종료 코드는 `result`에서 읽고, 0이 아니면 실패다. 종료 코드를 모르면 테스트 로그로 세지 않는다. (v1.11)
- [x] (P1) agy 세션 노트와 Notion Tool 속성은 "Antigravity"다. (v1.11)
- [x] (P1) 세션 노트를 만든 뒤 같은 세션에 턴이 늘면 `vibelog sessions`의 노트 칸에 새 턴 수가, 그 턴에 AI 파일 변경이 있으면 변경 수가 붙는다. 진행 중인 세션도 같다. (v1.12)
- [x] (P1) `vibelog note --session`으로 다시 만들면 새 턴 표시가 사라진다. (v1.12)
- [x] (P1) 생성에 실패해 대기 중인 사이에 턴이 늘고 다음 실행에서 성공하면, 늘어난 턴은 노트에 들어간 것으로 보고 새 턴으로 세지 않는다. (v1.12)
- [x] (P1) 노트를 만들면 `tmp/note-<id>/usage.json`에 `claude -p` 사용량이 시도마다 한 항목씩 남고, 노트 텍스트와 사용량이 아닌 키는 없다. (v1.13)
- [x] (P1) 다시 만들면 `usage.json`은 그 실행의 시도만 남고, 크기 상한으로 부르지 않았으면 지난 파일이 지워진다. (v1.13)
- [x] (P1) 출력의 JSON 문법만 깨졌으면 재시도에 자료를 보내지 않고 깨진 출력만 보내며, 고친 노트의 내용이 저장된다. (v1.14)
- [x] (P1) 질문이 있는 범위의 출력에 `prompt_review`가 없으면 자료 전체로 1회 재시도하고, 또 없으면 노트는 대기로 남는다. (v1.14)
- [x] (P1) 거절 이유와 출력은 마스킹되어 `rejected.json`에 남고, 다시 만들어 한 번에 성공하면 지난 파일이 지워진다. (v1.14)
- [x] (P1) `install-hooks`는 `~/.gemini/antigravity-cli`가 있으면 `~/.gemini/config/hooks.json`에 `"vibelog"` Hook을 넣고 다른 Hook은 그대로 둔다. `--uninstall`은 `"vibelog"`만 뺀다. `doctor`가 등록 상태를 보여준다. (v1.11)

## 13. 저장소 구조

모노레포가 아니라 Python 패키지 하나입니다. `uv`로 관리하고 `uv tool install -e .`로 `vibelog` 명령을 설치합니다.

```text
vibelog/
  pyproject.toml
  src/vibelog/
    hook.py          # Hook 진입점: stdin → 마스킹 → 스풀 (표준 라이브러리만 사용)
    snapshot.py      # 임시 인덱스 + write-tree
    redact.py        # 제외 경로, 비밀정보 마스킹 (hook과 note 공용)
    ingest.py        # 스풀 → SQLite, 중복 제거, 턴 조립, diff 귀속
    providers/
      claude.py      # Claude Code 이벤트 정규화
      codex.py       # Codex 이벤트 정규화 (P1)
      agy.py         # Antigravity CLI 이벤트 정규화 (P1, v1.11)
    note.py          # 자료 모으기 → claude -p → 검사
    schema.py        # Pydantic 노트 스키마
    notion.py        # upsert, 재시도, 상태 가져오기
    db.py            # 연결, 마이그레이션
    cli.py           # typer: add, move, pause, resume, note, sync, notion-setup, forget, export, doctor, install-hooks, sessions, search, week
  migrations/
    001_init.sql
  prompts/
    note.md          # 노트 생성 지시문
  tests/
    fixtures/claude/ # 실제 Hook에서 저장한 입력 샘플
    fixtures/codex/
    fixtures/agy/
  docs/PRD.md
```

**의존성은 최소한으로 둡니다:** typer, pydantic, httpx, keyring, python-ulid. `hook.py`는 시작 속도를 위해 표준 라이브러리만 import합니다.

**`vibelog doctor`** 는 Hook 설치 여부, 워커 작업 스케줄러 등록, 스풀 적체량, 마지막 오류, Notion 연결을 한 번에 보여줍니다. 대시보드 화면 대신 이 명령 하나로 상태를 확인합니다.

## 14. 리스크와 1인 운영 원칙

가장 큰 리스크는 기술이 아니라 "다 만들기 전에 지쳐서 멈추는 것"입니다. 그래서 2주차부터 실제로 쓰는 상태를 만드는 것을 일정의 기준으로 삼았습니다.

| 리스크 | 대응 |
| --- | --- |
| 중간에 동기를 잃고 멈춤 | M1에서 수집부터 만들어 데이터가 쌓이게 함. 언제 다시 시작해도 쌓인 데이터로 노트를 만들 수 있음 |
| 노트가 쌓이기만 하고 안 읽힘 | 주 1회 15분 회고(Draft 정리). M4 뒤 2주 동안 안 읽힌다면 노트 단위와 분량을 다시 설계 |
| CLI Hook 스키마 변경 | 실제 입력을 fixture로 저장하고 providers/로 분리. 알 수 없는 필드는 payload\_json에 그대로 보관. CLI 업데이트 후 `vibelog doctor`로 확인 |
| `claude -p` 사용량·정책 변경 | 하루 노트 수가 적어 사용량 영향 작음. 막히면 프롬프트 파일을 열어 대화형으로 실행하는 수동 경로도 유지 |
| LLM의 잘못된 구조 설명 | 근거 ID 필수, "추론" 라벨, Draft 검토 후에만 Published |
| 민감 코드 외부 전송 | 등록 프로젝트만 수집, 두 번 마스킹, 민감 프로젝트는 capture\_enabled=0 |
| 큰 리포에서 Hook 지연 | 스냅샷 2초 초과 시 해당 프로젝트 스냅샷 자동 비활성화 |

**착수 전 30분 확인할 것 (M0)**

- [x] 설치된 Claude Code에 "stdin을 파일로 덤프만 하는" Hook을 달고 세션 하나를 돌려, 이벤트별 실제 필드를 fixture로 저장한다. 특히 Stop의 `last_assistant_message` 유무와 PostToolUse Edit의 `tool_input` 모양을 확인한다.
- [x] 같은 방식으로 Codex CLI Hook 입력을 저장하고, 파일 수정이 PostToolUse에 정말 안 잡히는지 확인한다.
- [x] Windows에서 Hook 명령이 어떤 셸로 실행되는지 확인하고, Python 경로를 절대경로로 지정한다.
- [x] `claude -p --output-format json --allowedTools "Read,Grep,Glob"`가 현재 버전에서 동작하는지 확인한다.
- [x] Notion integration을 만들고 허브 페이지에 연결한 뒤, `2026-03-11` 버전으로 data source 하나에 페이지를 만들어 본다.

**참고 문서**

- [Claude Code Hooks](https://code.claude.com/docs/en/hooks)
- [Codex Hooks](https://developers.openai.com/codex/hooks)
- [Codex CLI Hooks: Complete Guide (Daniel Vaughan)](https://codex.danielvaughan.com/2026/04/15/codex-cli-hooks-complete-guide-events-policy-patterns/) — PostToolUse가 Bash 전용이라는 근거
- [Notion API Upgrade Guide 2026-03-11](https://developers.notion.com/guides/get-started/upgrade-guide-2026-03-11)
- [Notion API Request Limits](https://developers.notion.com/reference/request-limits)
