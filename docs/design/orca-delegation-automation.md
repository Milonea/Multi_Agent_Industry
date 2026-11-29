# 설계 제안: Orca 위임 흐름 자동화

- 상태: 결정됨(2026-11-29, 저장소 소유자 승인). 단계별 구현 중: 1단계 `delegate finish`, 2단계 `delegate start`, 3단계 정리 구현
- 작성일: 2026-11-29
- 관련 문서: [Runtime Adapter의 Orca 계획 및 수집](../runtime-adapters.md#orca-계획-및-수집), [보안 모델의 Orca 계획·수집 경계](../security-model.md#orca-계획수집-경계)

## 1. 배경

v0.2.0까지 MAI의 Orca 연동은 계획(`dispatch-plan`)과 수집(`ingest-orca-result`) 두 명령뿐입니다. 그 사이의 실행, 영수증 작성, 정리는 Coordinator가 직접 이어 붙입니다. 실제 프로젝트 5개의 시범 운영에서 Task 하나마다 다음 일곱 단계를 손으로 처리했습니다.

| # | 단계 | 현재 방식 | 문제 |
| --- | --- | --- | --- |
| 1 | 계획 | `dispatch-plan --output-dir ...` | Repo ID를 따로 조회해야 함 |
| 2 | 실행 | 계획의 `argv`를 복사해 `orca orchestration worker-start` 실행 | 복사 실수. 계획과 다른 Agent로 시작하면 수집 단계에서 거부됨(v0.2.0의 `--runtime-agent`로 완화) |
| 3 | 식별자 기록 | 출력에서 `dispatchId`, `taskId`, Workspace를 눈으로 읽음 | 기록 위치가 정해져 있지 않음 |
| 4 | 대기 | Orca가 `worker_done`으로 Coordinator를 깨움 | (문제 없음. 폴링 금지가 Orca 규칙) |
| 5 | 영수증 작성 | `worker_done` 내용으로 receipt JSON을 직접 작성하고 `runtime_executed: true`를 직접 적음 | 실행 여부와 결과를 Coordinator의 손 입력에 의존함 |
| 6 | 수집 | `ingest-orca-result --request --worker-done --report` | 경로 세 개를 맞춰야 함 |
| 7 | 정리 | `worker-release`, `worktree rm --delete-branch` | 깨끗한 Worktree인지 사람이 판단함 |

가장 큰 위험은 5번입니다. 수락 판정의 핵심 입력인 "실제로 실행됐는가"와 "어떤 Agent가 실행했는가"가 Orca의 기록이 아니라 Coordinator가 손으로 만든 JSON에서 옵니다.

Orca 1.4.281에서 확인한 사실은 다음과 같습니다.

- `worker-start --json`은 기계가 읽을 수 있는 영수증을 냅니다.
- `worker-show --dispatch <id> --json --full`은 Dispatch 결과(`projection.outcome`), 생존 판정(`projection.liveness.verdict`), 실제 실행된 Agent(`worker.startOptions.launch.effective.agent`), Workspace, 남은 자원(`worker.residualResources`)을 돌려줍니다.
- `reportPath`는 `worker_done` 메시지 payload에만 있고 Dispatch 기록에는 없습니다.

## 2. 목표와 비목표

목표:

- Task 하나의 수동 단계를 일곱 개에서 두 번의 명령(시작, 마무리)으로 줄입니다.
- 수락 판정의 실행 사실(결과, 생존, 실행 Agent)을 Coordinator 입력이 아니라 Orca 기록에서 가져옵니다.
- 정리를 규칙으로 만듭니다. 깨끗하지 않은 Worktree는 지우지 않습니다.
- 계획과 수집의 순수 함수 성격(`dispatch-plan`, `ingest-orca-result`)은 그대로 둡니다.

비목표:

- 대기와 폴링. Orca가 Coordinator를 깨우는 모델을 유지하며, MAI가 완료를 기다리며 막히는 명령은 만들지 않습니다.
- 원격 배치(`--on`, paired server). 로컬 Orca만 대상으로 합니다.
- PR 생성과 병합, 수동 게이트 해제, 여러 Task의 DAG 실행.
- Orca 없이 실행되는 대체 Runtime.

## 3. 핵심 결정

### D1. MAI가 Orca를 직접 실행할 것인가

현재 보안 모델은 "Orca Adapter는 계획/수집 전용이며 프로세스 실행이 없다"입니다.

| 안 | 내용 | 장점 | 단점 |
| --- | --- | --- | --- |
| A. 현행 유지 + 보조 출력 | MAI는 계속 실행하지 않고, 영수증 생성기와 정리 계획만 추가 | 보안 경계 변화 없음 | 5번의 신뢰 문제를 못 고침. 수동 단계가 여전히 많음 |
| **B. 명시적 opt-in 실행기 (추천)** | 새 `delegate` 명령만 고정 허용 목록의 Orca 하위 명령을 실행. 기본은 dry-run, 실행은 `--execute`가 있을 때만 | 신뢰 문제와 수동 단계를 모두 해결. 기존 명령은 그대로 | 보안 경계가 "읽기 전용 Orca 조회 + 허용된 시작·정리"로 바뀜 |
| C. 대기까지 하는 단일 명령 | 시작 후 완료까지 기다렸다가 수집 | 명령 하나 | Orca의 폴링 금지 규칙과 충돌하고 Coordinator 세션을 막음. 채택하지 않음 |

추천은 B입니다. 실행 경계는 다음과 같습니다.

- 실행 파일은 `ORCA_CLI_COMMAND` 또는 명시한 `--orca <path>`의 절대 경로만 씁니다. `PATH`에서 찾지 않습니다(Linux의 `/usr/bin/orca`는 화면 낭독기).
- 셸을 쓰지 않고 argv 배열로 실행합니다. 허용 하위 명령은 `orchestration worker-start`, `orchestration worker-show`, `orchestration worker-release`, `worktree rm` 네 개로 고정하며, 항상 `--environment local`과 `--json`을 붙입니다.
- 각 호출에 시간 제한을 두고, 출력은 엄격한 JSON으로만 해석하며, 크기를 제한합니다. 오류 메시지에 경로, 프롬프트, 보고서 본문을 넣지 않습니다.
- `dispatch-plan`과 `ingest-orca-result`는 지금처럼 Orca를 실행하지 않습니다.

### D2. 수락 판정의 사실은 어디서 오는가

추천: `delegate finish`가 `worker-show --json --full`로 receipt를 직접 만듭니다.

- `outcome`, `stopReason`(liveness에서 매핑), `taskId`, `dispatchId`는 Orca 기록을 씁니다.
- `runtime_executed`는 Dispatch가 settled이고 Agent 터미널이 실제로 생성된 기록이 있을 때만 true입니다.
- Orca 기록의 실행 Agent(`effective.agent`)가 요청의 `runtime_agent`와 다르면 보고서를 거부합니다. 지금은 보고서에 적힌 값만 비교합니다.
- `reportPath`는 기존 경계를 유지합니다. 자동으로 따라가지 않고 Coordinator가 `--report`로 명시합니다. 편의를 위해 `worker_done` payload 파일을 넘기면 그 안의 경로를 후보로 보여 주되 여는 것은 명시한 경우뿐입니다.

### D3. 정리 정책

추천: 기본값 `--cleanup auto`.

- 수집이 수락(`accepted: true`)이면 `worker-release`를 실행합니다.
- 새로 만든 top-level Worktree(`effects`에 `created_top_level`)만 삭제 후보입니다. 그 Worktree에 변경이 없고(`git status --porcelain` 비어 있음) 브랜치에 push하지 않은 Commit이 없을 때만 `worktree rm --delete-branch`를 실행합니다.
- 기존 Worktree(`workspace: existing`)와 현재 Worktree는 절대 지우지 않습니다.
- 수락되지 않았거나, 변경이 남았거나, 확인할 수 없으면 아무것도 지우지 않고 이유를 보고합니다. `--cleanup keep`은 release도 하지 않습니다.
- 구현 보완: Worktree가 MAI 체크아웃이나 현재 디렉터리와 겹치면 지우지 않습니다. "push하지 않은 Commit"은 upstream이 없는 Worker 브랜치도 판단할 수 있도록 어느 원격에도 없는 Commit(`rev-list HEAD --not --remotes`)으로 확인합니다. release가 끝나지 않은 경우(`release_pending`)를 위해 재시도 명령 `delegate cleanup --task-id`를 추가했습니다.

### D4. 실행 기록 위치

`delegate start`는 Task마다 개인 실행 기록을 남깁니다.

- 위치: 개인 설정 디렉터리의 `runs/<task_id>/`(0700/0600, 저장소 밖). 계획 파일 세 개와 `start.json`(상태, dispatchId, Orca taskId, 시작 시각), 마무리 뒤 `finish.json`을 둡니다. 구현에서는 덮어쓰기를 피하려고 처음 설계의 `run.json` 하나 대신 시작과 마무리를 별도 파일로 남깁니다.
- Workspace 경로 같은 개인 위치 정보가 들어가므로 저장소나 오버레이에 기록하지 않습니다.
- 같은 `task_id`로 다시 시작하면 거부합니다. 재시도는 새 `task_id`를 씁니다(기존 `TaskRetryState` 규칙 유지).

## 4. 명령 설계(안 B 기준)

```text
python -m agent_runtime delegate start --project <id> --role <role> --objective-file <file> \
    --task-id <YYYYMMDD-...> [--agent <agent_id>] [--runtime-agent codex|claude] \
    [--orca-repo-id <id>] [--orca <path>] [--execute]
```

1. 기존 `dispatch-plan`으로 계획을 만들어 실행 기록 디렉터리에 저장합니다.
2. `--execute`가 없으면 실행할 argv만 출력하고 끝냅니다(dry-run).
3. `--execute`가 있으면 계획의 argv에 `--json`을 붙여 `worker-start`를 실행하고, 영수증의 `dispatchId`와 `taskId`를 `run.json`에 기록합니다.
4. 출력: MAI task_id, dispatchId, "Orca가 worker_done으로 깨울 때 `delegate finish`를 실행하라"는 안내. Coordinator는 여기서 턴을 끝냅니다.

```text
python -m agent_runtime delegate finish --task-id <task_id> [--report <path>] \
    [--worker-done <payload.json>] [--cleanup auto|keep] [--orca <path>]
```

1. `run.json`에서 dispatchId를 읽고 `worker-show --json --full`을 실행합니다.
2. Orca 기록으로 receipt를 만들고, 실행 Agent를 대조한 뒤 기존 `map_result`로 수집합니다.
3. D3 규칙으로 정리하고 `run.json`에 결과를 기록합니다.
4. 출력: 기존 `ingest-orca-result` 결과에 `orca_facts`와 `cleanup` 요약을 더한 JSON.

```text
python -m agent_runtime delegate status [--task-id <task_id>]
```

실행 기록 목록과 각 Dispatch의 현재 상태를 읽기 전용으로 보여 줍니다(`worker-show`만 호출).

## 5. 보안 모델 변경

안 B를 채택하면 [보안 모델](../security-model.md#orca-계획수집-경계)의 "프로세스 실행 없음"을 다음으로 바꿉니다.

- `dispatch-plan`과 `ingest-orca-result`는 프로세스를 실행하지 않습니다.
- `delegate` 명령만 D1의 허용 목록으로 로컬 Orca를 실행합니다. `start`는 `--execute`가 있을 때만 시작하고, `finish`의 삭제는 D3 조건을 모두 만족할 때만 합니다.
- MAI는 Worker의 검증 명령을 실행하지 않고 수동 게이트를 해제하지 않으며, 원격 Orca나 외부 서비스에 연결하지 않습니다.

## 6. 검증 전략

- 단위 테스트는 실제 Orca를 쓰지 않습니다. 테스트용 가짜 `orca` 실행 파일(합성 JSON 응답)을 `--orca`로 지정합니다. 다음을 확인합니다.
  - 허용 목록 밖 명령 거부, 시간 초과, 잘못된 JSON, 실행 Agent 불일치
  - 정리 조건: 변경이 남은 Worktree, 기존 Worktree, 수락 실패 시 삭제 금지
- Windows CI에서도 같은 테스트를 실행합니다. 가짜 실행 파일은 Python 스크립트로 만들고 `sys.executable`로 실행합니다.
- 수동 인수 검사: 실제 프로젝트 하나에서 읽기 전용 검증 Task를 `delegate start --execute`부터 `delegate finish`까지 실행하고, 수락 결과와 정리 결과를 확인합니다.

## 7. 단계별 도입

각 단계는 별도 PR이며 앞 단계만으로도 쓸모가 있습니다.

1. **`delegate finish`(Orca 조회만)**: `worker-show`로 receipt를 만들고 실행 Agent를 대조합니다. 손으로 만드는 receipt와 `runtime_executed` 수동 입력이 없어집니다. 정리는 하지 않습니다. 가장 위험이 낮고 효과가 큽니다.
2. **`delegate start`(dry-run 기본, `--execute`)**: 계획, 시작, 실행 기록을 묶습니다.
3. **정리(`--cleanup auto`)**: D3 규칙을 구현합니다.
4. **`delegate status`**와 문서 마무리, 수동 인수 검사.

## 8. 결정

2026-11-29 저장소 소유자가 추천안을 승인했습니다.

- D1: 안 B(명시적 opt-in 실행기)를 채택합니다. 허용 목록, 시간 제한, 로컬 전용 조건은 3절과 같습니다.
- D3: 정리 기본값은 `--cleanup auto`입니다.
- 실행 기록: 완료된 `runs/<task_id>/`는 자동으로 지우지 않고 사용자가 지울 때까지 둡니다.
- 1단계는 실행 기록(2단계)보다 먼저 들어가므로, `delegate finish`가 요청 파일과 dispatchId를 명시 인자(`--request`, `--dispatch`)로 받습니다. 2단계 이후에는 `--task-id`로 실행 기록에서 찾을 수 있게 합니다.

### 결정 전 질문(기록)

1. D1: 안 B(명시적 opt-in 실행기)로 보안 경계를 바꿔도 되는가. 아니라면 안 A로 1단계 일부(영수증 생성기)만 진행합니다.
2. D3: 정리 기본값을 `auto`로 할지, 안전하게 `keep`으로 두고 `auto`를 선택 옵션으로 할지.
3. 실행 기록 보존 기간: 완료된 `runs/<task_id>/`를 자동으로 지울지, 사용자가 지울 때까지 둘지(추천: 둠).
