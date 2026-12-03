# agy(Antigravity CLI) 수집 가능성 조사

2026-11-29 조사. 2026-12-03 실험 결과를 반영해 PRD v1.11로 구현했다 (아래 "실험 결과").

## 결론

agy(Antigravity CLI)는 수집할 수 있다. 조사한 PC에 1.5.20이 설치되어 있고, Claude Code와 비슷한 Hook과 transcript JSONL을 제공한다. 파일 수정이 도구 인자로 남아 Codex보다 근거가 풍부하다.

다만 Hook이 stdout에 JSON을 내야 해서 hook.py의 "stdout 금지" 규칙과 충돌한다. PRD에도 agy 관련 내용이 없다. 실제 payload 샘플은 아직 받아보지 않았다.

조사는 로컬 파일만 읽어서 했고, 설정은 아무것도 바꾸지 않았다.

## Hook 기능

공식 문서는 agy에 내장되어 있다: `~/.gemini/antigravity-cli/builtin/skills/agy-customizations/docs/hooks.md`. agy 로그(`~/.gemini/antigravity-cli/log/cli-*.log`)에 `loaded 1 named hooks`가 찍혀 실제로 동작하는 것도 확인했다.

| 이벤트 | 실행 시점 | VibeLog에서의 쓰임 |
| --- | --- | --- |
| SessionStart | 새 대화 시작 1회 | 세션 시작 |
| PreInvocation | 모델 호출 전 | 턴 시작, `lastUserInput`로 프롬프트 |
| PreToolUse | 도구 실행 전 (matcher 사용) | 필요 없음 (차단용) |
| PostToolUse | 도구 실행 후 (matcher 사용) | 도구 호출·실패 기록 |
| PostInvocation | 도구 호출이 끝난 뒤 | 미정 |
| Stop | 실행 루프 종료 | 턴 종료, Git 스냅샷 시점 |

**설정 위치**

- 사용자 전체: `~/.gemini/config/hooks.json`
- 워크스페이스별: `.agents/hooks.json`
- 형식:

```json
{
  "vibelog": {
    "Stop": [
      {"type": "command", "command": "...", "timeout": 10}
    ],
    "PostToolUse": [
      {"matcher": "*", "hooks": [{"type": "command", "command": "...", "timeout": 10}]}
    ]
  }
}
```

PreToolUse·PostToolUse만 `{"matcher", "hooks"}`로 감싸고, 나머지 이벤트는 핸들러 목록을 바로 쓴다.

**payload 공통 필드** (stdin JSON, camelCase): `conversationId`, `workspacePaths`, `cwd`, `transcriptPath`, `artifactDirectoryPath`, `modelName`, `lastUserInput`, `hookEventName`

**이벤트별 추가 필드**

- PostToolUse: `toolCall {id, name, args}`, `stepIdx`, 실패하면 `error` (예: `"exit status 1"`)
- Pre/PostInvocation: `invocationNum`, `initialNumSteps`
- Stop: `executionNum`, `terminationReason` (`NO_TOOL_CALL`, `ERROR`, `USER_CANCELED` 등), `error`, `fullyIdle`, `continuationActive`

**실행 방식**: Windows에서는 `cmd /c`로 실행되고, 작업 디렉터리는 hooks.json이 있는 폴더다. 기본 timeout은 30초이고 동기로 실행된다. 출력은 stdout JSON이며, PostToolUse는 `{}`를 기대한다.

## Transcript 형식

대화마다 `~/.gemini/antigravity-cli/brain/<conversationId>/.system_generated/logs/`에 `transcript.jsonl`(긴 필드는 잘림)과 `transcript_full.jsonl`(전체)이 남는다. VibeLog는 `transcript_full.jsonl`을 읽으면 된다. 기존 대화 13개를 확인했다.

한 줄이 한 단계(step)이고, 공통 키는 `step_index`, `source`, `type`, `status`, `created_at`이다.

| type | source | 내용 |
| --- | --- | --- |
| USER_INPUT | USER_EXPLICIT | 사용자 프롬프트 (`content`에 `<USER_REQUEST>`로 감싸임) |
| PLANNER_RESPONSE | MODEL | `thinking`, `tool_calls[{name, args}]`, 토큰 수, `model` |
| GENERIC | MODEL | 도구 실행 결과 텍스트. 실패하면 `status: ERROR`와 `error` |
| SYSTEM_MESSAGE | SYSTEM | 시스템이 넣은 메시지 |

관찰된 도구는 read_file 52회, edit_file 29회, search_web 17회, run_command 6회, write_file 4회다.

| 도구 | args | 근거 수준 (제안) |
| --- | --- | --- |
| edit_file | `Path`, `Target`, `Replacement` | Observed |
| write_file | `Path`, `Content`, `Overwrite` | Observed |
| run_command | `CommandLine`, `WaitMsBeforeAsync`, `toolSummary` | 명령이 바꾼 파일은 Correlated |

run_command의 종료 코드는 결과 단계 텍스트에 `Command exited with code 0.`으로 남는다. Codex처럼 transcript에서 읽어야 한다.

결과 단계(GENERIC)에는 도구 이름이나 호출 id가 없다. 도구를 병렬로 호출하면 결과가 순서대로 이어지지만, 순서만으로 짝짓기는 불확실하다.

## 걸리는 점

| 문제 | 내용 | 대응 방향 |
| --- | --- | --- |
| stdout 규칙 충돌 | agy는 Hook 출력으로 stdout JSON을 요구한다. CLAUDE.md의 hook.py 규칙은 stdout에 아무것도 쓰지 않는 것이다 | 빈 stdout이 허용되는지 실험한다. 안 되면 agy만 `{}`를 출력하도록 PRD에 예외를 적는다 |
| 동기 실행 | 도구를 호출할 때마다 Hook이 끝날 때까지 agent가 멈춘다 | 300ms 목표를 실측한다. PostToolUse를 빼고 PreInvocation·Stop만 쓰는 것도 검토한다 |
| hooks.json 덮어쓰기 | 다른 도구(Orca, herdr)가 사용자 전체 hooks.json을 통째로 덮어쓴 흔적이 있다 | 기존 항목을 보존해 병합한다. `vibelog doctor`에서 등록 상태를 검사한다 |
| 결과 짝짓기 | transcript의 결과 단계에는 도구 이름·id가 없다 | PostToolUse payload의 `toolCall.id`·`stepIdx`로 보완한다 |
| PRD 부재 | PRD에 agy·Antigravity 관련 내용이 없다 | Codex 때처럼 PRD 버전을 올리고 단계를 추가한다 |
| 샘플 없음 | 실제 Hook payload를 아직 받아보지 않았다. 위 내용은 문서 기준이다 | 다음 작업의 실험으로 확보한다 |

## 다음 작업

첫 작업은 실제 payload를 받아보는 실험이다. CLAUDE.md 규칙상 테스트 fixture는 실제 샘플이어야 하므로, 이걸 먼저 해야 구현을 시작할 수 있다.

1. 테스트용 리포를 하나 정한다.
2. 그 리포에 `.agents/hooks.json`을 둔다. 여섯 이벤트 모두에 stdin을 파일로 저장하기만 하는 Hook을 건다. 사용자 전체 hooks.json은 건드리지 않는다.
3. agy로 짧은 세션을 돌린다. 파일 수정, 성공하는 명령, 실패하는 명령을 한 번씩 포함한다.
4. 받은 payload와 transcript를 마스킹해 `tests/fixtures/agy/`에 둔다.

**실험으로 확인할 것**

- [ ] stdout이 비어 있어도 agy가 오류 없이 진행하는가
- [ ] Hook 실행 시간이 300ms 이내인가 (`cmd /c` + Python 절대 경로)
- [ ] 워크스페이스 `.agents/hooks.json`이 trust 없이도 로드되는가
- [ ] PostToolUse의 `toolCall.id`가 transcript에도 나타나는가
- [ ] 실패한 run_command의 `error` 값과 종료 코드가 어떻게 남는가
- [ ] Stop이 턴마다 한 번씩 오는가 (`executionNum`, `continuationActive`)
- [ ] 한글 프롬프트가 UTF-8로 깨지지 않고 들어오는가

실험이 끝나면 PRD에 agy 수집 단계를 추가하고, 12장 방식으로 인수 테스트부터 작성한다.

## 실험 결과 (2026-12-03, agy 1.5.22)

테스트 리포의 `.agents/hooks.json`에 stdin만 저장하는 Hook을 걸고 두 턴을 돌렸다. 샘플은 `tests/fixtures/agy/`.

- [x] stdout이 비어 있어도 agy가 오류 없이 진행한다.
- [x] Hook 스크립트 자체는 1~3ms (Python 시작 포함 약 90ms).
- [ ] 워크스페이스 `.agents/hooks.json`은 폴더 신뢰 창이 뜬 뒤 로드됐다. VibeLog는 사용자 전체 hooks.json에 등록한다.
- [x] PostToolUse 입력에 문서에 없는 `result`(도구 결과 텍스트)가 있다. 그래서 transcript로 결과를 짝지을 필요가 없다. `toolCall.id`는 transcript에 없다.
- [x] 실패한 run_command도 `error`는 `""`이고, 종료 코드는 `result`의 `Command exited with code 1.`에만 있다. `sys.exit(3)`이 code 1로 남았다(PowerShell을 거치는 것으로 보임).
- [x] Stop은 턴마다 한 번 온다(`executionNum: 0`, `continuationActive: false`). Stop 입력에 답변이 없어 transcript에서 읽는다.
- [x] 한글 프롬프트가 UTF-8로 깨지지 않는다.
- PreInvocation은 모델 호출마다 오고(턴당 3번), 사용자 메시지 뒤 첫 호출만 `invocationNum: 0`이다. `initialNumSteps`는 그 턴 USER_INPUT의 step_index + 1.
- 로그의 `JSON hook command stderr: #< CLIXML`은 herdr Hook(PowerShell)의 것이다.
