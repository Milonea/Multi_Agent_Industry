# Orca 실제 기능 확인

MAI 운영 계층(`mai`)이 기대는 Orca 기능을 설치된 Orca에서 직접 확인한 기록입니다. 확인하지 않은 명령이나 필드는 가정하지 않습니다.

- 확인일: 2026-12-01
- Orca: 1.4.284 (macOS, `orca --version`)
- 근거: `orca --help`, `orca orchestration <명령> --help`, `orca agent-context --json`(명령 419개 스키마), `orca skills get orchestration`, 테스트 저장소에서 실제 워커 실행

## 기능 표

| 기능 | 결과 | 근거 |
| --- | --- | --- |
| 워커 생성 | 있음 | `orchestration worker-start (--task \| --spec \| --spec-file) (--agent \| --terminal)` |
| 독립 작업 공간 | 있음 | `--worktree new-top-level --repo id:<repoId> --name <이름>`. 실제 실행에서 `~/orca/workspaces/<repo>/<이름>`에 새 worktree 생성을 확인함 |
| Claude Code·Codex 실행 | 있음 | `--agent claude`, `--agent codex`. 실제 실행에서 두 에이전트 모두 확인함 |
| 모델 선택 | 있음 | `--model <id>`, `--effort <level>`(`--model` 필요) |
| 저장소 등록과 repoId 조회 | 있음 | `orca repo add --path <경로>`, `orca repo list --json`의 `id` |
| 병렬 워커 | 있음 | 서로 다른 저장소 워커 2개가 동시에 `ready` 상태임을 확인함 |
| 상태 조회 | 있음 | `worker-list`(행마다 `state`, `liveness`, `terminalState`, `workspace`)와 `worker-show --full`(`dispatch.status`, `worker.state`, `worker.stage`, `effects`, `residualResources`). 읽기 전용이며 메일을 소비하지 않음 |
| 에이전트 간 메시지 | 있음 | `send`, `reply`, `check`, `inbox`. 메시지 유형: status, dispatch, worker_done, merge_ready, escalation, handoff, decision_gate, question |
| `worker_done` payload | 있음 | `taskId`, `dispatchId`, `outcome`, `filesModified`, `reportPath`. `reportPath`는 워커 worktree 안의 절대 경로이며 메일에만 있고 Dispatch 기록에는 없음 |
| 작업 의존성 | 있음 | `run-create` 후 `task-create --deps <json>`, `task-list --ready` |
| 동시 실행 한도 | 없음 | `worker-start`, `task-create`에 한도 옵션이 없음. `--max-concurrent`는 폐지된 `coordinator-start`에만 남아 있음 |
| 재시도·백오프 큐 | 없음 | `worker-start --retry-of`는 수동 재시도 한 번만 지원 |
| 세션 재개 | 있음 | `run-use <runId>`, `run-current`, `inbox --terminal run:<runId>` |
| 정리 | 있음 | `worker-release`(완료 워커 터미널), `worker-stop`(실행 중 워커 중단), `worktree rm`. 수락된 `worker_done` 뒤 약 2분이 지나면 터미널이 자동 해제됨(`autoReleaseAt`) |
| 예약 실행 | 있음 | `automations create --trigger <cron\|preset> --provider claude\|codex --workspace <선택자>` |
| 오케스트레이션 이벤트 트리거 | 없음 | `automations trigger-options`의 이벤트는 Slack과 GitHub뿐이며 `worker_done` 이벤트는 없음 |
| Orca 터미널 밖에서 워커 시작 | 거부 | 환경 변수가 없는 셸(launchd와 같은 조건)에서 `worker-start`를 실행하면 `no_active_sender_terminal`로 거부됨. 같은 셸에서 `worker-show`, `automations list` 같은 읽기 명령은 동작함 |

## 운영 계층 설계 질문

### 1. 백그라운드 `mai run`의 60초 주기 `worker-show` 조회

Orca 규칙에 맞지 않습니다. Orca orchestration 안내는 폴링과 감시 스크립트를 금지하고 "Orca가 깨운다"를 원칙으로 둡니다. 저장소의 `docs/design/orca-delegation-automation.md`도 같은 원칙을 따릅니다. `worker-show`가 메일을 소비하지는 않지만, 주기적으로 조회하는 루프는 이 원칙에 어긋납니다.

조회 루프를 두어도 쓸모가 없다는 점도 실제로 확인했습니다. launchd 프로세스는 Orca 터미널 밖에 있어 `worker-start` 자체가 `no_active_sender_terminal`로 거부됩니다. 완료 보고에 필요한 `reportPath`도 워커를 시작한 세션에 오는 `worker_done` 메일에만 있습니다.

변경한 내용:

- `mai tick`과 `mai run`은 실행 중 워커를 조회하지 않습니다. 상태는 `worker_done` → `mai finish`로만 넘어갑니다.
- 세션을 다시 열었을 때만 `mai tick --reconcile`로 한 번 읽기 전용 조회를 합니다. 이 조회를 반복하지 않습니다.
- `no_active_sender_terminal`은 재시도해도 해결되지 않으므로 `차단됨`으로 두고 시도 횟수를 쓰지 않습니다.

### 2. Orca의 작업 큐, 의존성, 동시 실행 한도

Orca는 Run 안의 Task 의존성(`task-create --deps`, `task-list --ready`)을 제공합니다. 하지만 동시 실행 한도, 에이전트별 한도, 같은 프로젝트 순차 실행, 재시도 백오프는 제공하지 않습니다.

MAI 대기열에는 Orca가 다루지 않는 업무도 있습니다. 메인 세션 직접 처리 업무, 승인 대기, 기억 주입이 그렇습니다. 그래서 `agent_runtime/ops/scheduler.py`의 한도와 재시도는 그대로 둡니다.

Orca에 넘긴 것은 예약 실행입니다. 무인 운영의 주기 실행은 launchd 루프 대신 Orca automation이 맡습니다([운영 안내](operations.md)의 "무인 운영").

### 3. `worker_done`을 받았을 때 `mai finish`를 자동으로 실행하는 공식 경로

전용 Hook은 없습니다. automation 이벤트에 `worker_done`이 없기 때문입니다.

공식 경로는 워커를 시작한 에이전트 세션 자체입니다. Orca가 그 세션을 `worker_done` 메시지로 깨우고, 메시지 payload에 `reportPath`가 들어 있습니다. 시나리오 A에서 메인 세션이 이 메시지로 깨어나 `mai finish`를 실행하는 흐름을 확인했습니다.

`.claude/commands/mai.md`는 이 동작에 맞춰 고쳤습니다.

- 업무는 Orca 세션 안에서 시작합니다.
- 턴을 끝내고 깨어나면 `reportPath`로 `mai finish`를 실행합니다.
- outcome이 failed이거나 escalation이 오면 `mai fail --retry`로 처리합니다.

### 4. 사용량 한도로 워커가 시작되지 않을 때의 오류 코드

확인하지 못했습니다. Orca 명령 스키마에는 사용량·요금 한도 관련 오류 코드가 없습니다(`usage`, `rate`, `quota` 검색 결과 0건).

`worker-start`는 에이전트 CLI가 준비됐는지 확인하지 않으며, 준비되지 않으면 `agent_readiness` 시간 초과로 실패합니다(`failedStage` 포함). 사용량 한도는 워커가 시작된 뒤 에이전트 세션 안에서 나타날 가능성이 높습니다(추정). 이때는 워커가 `worker_done --outcome failed`나 escalation을 보냅니다.

현재 처리 방식:

- 코드가 있는 시작 실패는 백오프 뒤 재시도합니다. 두 번째 시도부터는 대체 런타임(Claude ↔ Codex)을 씁니다.
- 결과를 알 수 없는 시작은 `차단됨`으로 두고 재시도하지 않습니다.

실제 한도 상황에서 받은 코드는 확인되는 대로 `START_BLOCKING_CODES`나 재시도 분류에 추가합니다.
