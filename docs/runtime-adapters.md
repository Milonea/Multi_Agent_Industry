# Runtime Adapter

## Orca 계획 및 수집

수동 게이트는 spec의 전용 섹션에 기록합니다. 현재 delegation-request 계약에는 수동 게이트 전용 필드가 없으므로 요청 JSON에는 추가하지 않습니다. Report 예제의 교체 마커가 어디든 남은 결과는 수집 시 잘못된 보고서로 처리합니다.

`python -m agent_runtime dispatch-plan --project sample-project --role implementer --objective-file objective.txt --task-id sample-task`는 요청 계약, Task spec, 제안 argv를 JSON으로 출력합니다. Orca를 호출하지 않습니다. 실행은 orchestration 스킬을 가진 Coordinator가 담당합니다. 실제 Orca Host 실행 연동은 합성 입력으로만 검증했습니다.

계획·실행·수집·정리를 한 흐름으로 묶는 자동화는 [설계](design/orca-delegation-automation.md)에 따라 단계별로 구현합니다. 네 단계(`delegate finish`, `delegate start`, 정리, `delegate status`)를 모두 구현했습니다.

`python -m agent_runtime delegate start --project <id> --role <role> --objective-file <file> --task-id <YYYYMMDD-이름> [--agent] [--runtime-agent] [--orca-repo-id] [--orca] [--execute]`는 `dispatch-plan`과 같은 계획을 만듭니다.

- `--execute`가 없으면 계획과 실행할 argv만 출력하고 파일을 쓰지 않으며 Orca도 실행하지 않습니다.
- `--execute`가 있으면 계획을 개인 실행 기록 디렉터리(개인 설정 디렉터리의 `runs/<task_id>/`, 0700/0600, 환경 변수 `MULTI_AGENT_INDUSTRY_RUNS_DIR`로 변경 가능)에 저장하고 `orchestration worker-start`로 Worker를 시작합니다. Orca의 Dispatch ID를 `start.json`에 기록하고, 시작 영수증의 Worktree를 읽을 수 있으면 당시 브랜치와 공통 Git 디렉터리도 정리 전용 개인 정보로 기록합니다. 이 정보는 명령 출력에 포함하지 않으며 Git을 읽지 못해도 시작은 성공으로 둡니다.
- 같은 task_id의 실행 기록이 있으면 거부합니다. 재시도는 새 task_id를 씁니다. 계획에 `<repoId>` 같은 자리표시자가 남아 있으면 아무것도 쓰기 전에 거부합니다.
- 시작이 실패하면 `start.json`에 `start_failed`와 Orca 오류 코드를 기록합니다. 시간 초과처럼 결과를 알 수 없으면 `start_unknown`을 기록합니다. 어느 경우에도 자동으로 다시 시작하지 않으며, `orca orchestration worker-list`로 먼저 확인해야 합니다.
- 시작한 뒤에는 Coordinator가 턴을 끝내고, Orca가 `worker_done`으로 깨우면 `delegate finish --task-id <task_id> --report <보고서>`를 실행합니다. `finish`는 실행 기록에서 요청과 Dispatch ID를 찾고 결과 요약을 `finish.json`에 남깁니다. 가장 최근 기록의 `accepted`가 `false`인 Task만 새 `--report`를 반드시 지정해 다시 마무리할 수 있습니다. 수락된 Task는 다시 마무리할 수 없습니다. 첫 기록은 `finish.json`, 이후는 `finish-2.json`부터 `finish-5.json`까지 별도 파일에 보존하며 총 5회까지 허용합니다. 재마무리에도 실행 Agent 일치·settled 확인과 자동 정리를 동일하게 적용합니다.
- 실행 기록은 자동으로 지우지 않습니다.

위임 spec의 보고 안내는 식별자 필드와 `scope`를 예제 그대로 복사하도록 요구합니다. 실제 수행 범위는 `summary`, `evidence`, `remaining_work`에 설명합니다.

`delegate finish`는 기본값 `--cleanup auto`로 정리까지 합니다. `--cleanup keep`이면 아무것도 정리하지 않습니다.

1. 결과가 수락(`accepted: true`)된 경우에만 정리합니다. 수락되지 않으면 Worker와 Worktree를 그대로 둡니다.
2. `orchestration worker-release`로 Worker를 놓습니다. `released`, `already_released`, `retained`가 아니면(예: `release_pending`) 여기서 멈춥니다.
3. Orca가 이 Worker를 위해 새로 만든 top-level Worktree(`created_top_level`)만 삭제 후보입니다. 기존 Worktree를 재사용한 Worker는 지우지 않습니다.
4. 읽기 전용 git 검사(`rev-parse --show-toplevel`, `status --porcelain`, `rev-list HEAD --not --remotes`)로 다음을 모두 확인합니다: Worktree 루트이고, MAI 체크아웃·현재 디렉터리와 겹치지 않으며, 커밋하지 않은·추적하지 않는 변경이 없고, 어느 원격에도 없는 Commit이 없음.
5. 모두 만족하면 `worktree rm --delete-branch`로 지웁니다. Orca는 병합을 증명할 수 없는 브랜치는 남깁니다.
6. Worktree가 `removed` 또는 `already_removed`가 된 뒤에는 시작할 때 기록한 원래 브랜치를 별도로 확인합니다. `main`·`master`와 원격 HEAD가 가리키는 저장소 기본 브랜치는 항상 남깁니다. 그 밖의 브랜치가 남아 있고 어떤 Worktree에도 체크아웃되지 않았으며 `rev-list --count <branch> --not --remotes`가 0일 때만 `git branch -d`로 안전 삭제합니다. 강제 삭제는 하지 않으며, 조건을 증명할 수 없으면 이유와 함께 남깁니다. 원래 브랜치 정보가 없는 이전 실행 기록은 `not_recorded`로 처리합니다.

결과는 출력과 가장 최근 마무리 기록의 `cleanup`(`released`, `release_state`, `worktree`: `removed`·`already_removed`·`none`·`kept`, `reason`, `initial_branch`: `deleted`·`kept`·`absent`·`not_recorded`, `initial_branch_reason`)에 남고 Worktree 경로와 브랜치 이름은 포함하지 않습니다. 보고서는 정리 전에 읽으므로, Worktree 안의 무시된 경로에 둔 보고서 파일은 정리와 함께 지워질 수 있습니다. 정리가 끝나지 않았으면(`release_pending`, 안전 조건을 아직 만족하지 않은 원래 브랜치 등) 나중에 `delegate cleanup --task-id <task_id>`로 다시 시도합니다. 정리가 끝나면 `cleanup.json`을 남기고 더 이상 실행하지 않습니다.

`python -m agent_runtime delegate status [--task-id <task_id>] [--offline] [--orca <절대 경로>]`는 실행 기록을 최신 task_id 순으로 보여 줍니다. `status`와 `cleanup`은 같은 Task에서 번호가 가장 큰 마무리 기록을 사용합니다(`finish.json`은 첫 번째 기록). 수락되지 않은 Task의 `next`는 보고서를 고친 뒤 `delegate finish --task-id <task_id> --report <보고서>`로 다시 마무리하도록 안내합니다. 각 항목의 `state`, 사람이 확인해야 하는지(`attention`), 이유(`reason`), 다음 명령(`next`)을 출력하며 경로는 포함하지 않습니다.

| state | attention | 의미와 다음 행동 |
| --- | --- | --- |
| `running` | 아니요 | 시작됐고 Orca 기준 아직 끝나지 않음 |
| `awaiting_finish` | 예 | Worker가 끝났지만 `delegate finish`를 하지 않음 |
| `done` | 아니요 | 수락되고 정리까지 끝남 |
| `done_kept` | 아니요 | 수락됐고 `--cleanup keep`으로 정리하지 않음 |
| `cleanup_incomplete` | 예 | 수락됐지만 정리가 끝나지 않음. `delegate cleanup --task-id`로 재시도 |
| `not_accepted` | 예 | 결과가 수락되지 않아 정리하지 않음. 검토 후 수동 정리 |
| `start_failed` | 예 | Orca가 시작하지 못함. 새 task_id로 재시도 |
| `start_unknown` | 예 | 시작 결과 불명. 먼저 `orca orchestration worker-list` 확인 |
| `planned_only` | 예 | 계획만 있고 시작 기록이 없음 |
| `unreadable`·`invalid_record` | 예 | 실행 기록을 읽을 수 없거나 형식이 다름 |

Orca 조회는 끝나지 않은 Task(`running`)에만 읽기 전용 `worker-show`로 하며, Orca를 쓸 수 없으면 `orca: unavailable`과 함께 로컬 상태만 보여 줍니다.

`python -m agent_runtime delegate finish (--task-id <task_id> | --request delegation-request.json --dispatch <dispatchId>) [--report delegation-result.json] [--orca <절대 경로>]`는 손으로 쓰는 receipt 대신 로컬 Orca의 Dispatch 기록(`orchestration worker-show --full`)으로 receipt를 만들어 `ingest-orca-result`와 같은 규칙으로 수집합니다.

- 결과(`outcome`)와 실행 여부는 Orca 기록에서 가져옵니다. Agent 터미널이 생성되고 Dispatch 입력이 수락된 기록이 있어야 `runtime_executed`가 true가 됩니다.
- Orca가 실제로 실행한 Agent 종류가 요청의 `runtime_agent`와 다르면 보고서를 신뢰하지 않고 수락하지 않습니다.
- 아직 끝나지 않은 Dispatch는 거부합니다. `worker_done`을 받은 뒤 실행하세요. `succeeded`·`failed`가 아닌 결과는 `blocked`로 처리합니다.
- 출력은 수집 결과에 `orca_facts`(outcome, liveness, runtime_agent, runtime_executed, settled)를 더하며 Workspace 경로는 포함하지 않습니다. 보고서는 여전히 `--report`로 명시한 파일만 읽습니다.

선택 옵션은 `--agent`, `--runtime-agent`, `--orca-repo-id`, `--output-dir`입니다. `--runtime-agent`(`codex`·`claude`)는 overlay `runtime.agent` 기본값 대신 실제로 시작할 Worker 종류를 지정합니다. 사용량 한도 등으로 다른 Agent를 띄울 때 사용하며, 요청 계약의 `runtime_agent`, spec의 보고서 예제와 제안 argv의 `--agent`가 모두 같은 값으로 바뀌므로 `ingest-orca-result`의 식별자 일치 검사를 그대로 통과합니다. 계획과 다른 Agent로 Worker를 시작하면 보고서는 여전히 거부됩니다. 출력 디렉터리는 저장소 밖이어야 하며 POSIX에서 0700/0600을 적용합니다. delegation-request.json, task-spec.txt, dispatch-plan.json을 생성하며 덮어쓰지 않습니다. stdout과 저장된 계획의 argv는 동일한 실제 spec 경로를 포함합니다. 세 파일 생성은 트랜잭션이 아니므로 실패하면 일부 파일이 남을 수 있으며 새 출력 디렉터리로 재시도해야 합니다. Coordinator는 `orca project setups`로 Repo ID를 확인합니다. overlay Orca 프로젝트 ID는 Repo ID가 아닙니다. existing Workspace는 기존 Worktree selector를 채워야 합니다.

`python -m agent_runtime ingest-orca-result --request delegation-request.json --worker-done worker_done.json --report delegation-result.json`는 결과와 Handoff 수락 여부를 출력합니다. reportPath는 자동으로 열지 않습니다. Orca taskId와 MAI task_id는 별도 식별자입니다. report의 식별자와 scope는 요청과 같아야 합니다.

| 입력 | 결과 |
| --- | --- |
| succeeded + 유효 report | report 상태 |
| succeeded + 없거나 잘못된 report | partial |
| failed | failed |
| stopReason lost/exited/unverifiable | blocked |

Coordinator가 receipt의 `runtime_executed`를 boolean true로 명시해야 실행으로 인정합니다(기본 false). Dispatch 추적 근거는 작업 근거를 대체하지 않으며 추적 ID만 있는 결과는 수락하지 않습니다. 근거 없는 completed report는 partial로 낮추고 Handoff에서 거부합니다. holding은 Handoff에서 blocked로 전달합니다. receipt body는 요약에 복사하지 않습니다. spec 첫 줄(`Route: project:<id> @agent:<id>`)이 프로젝트와 담당 Agent를 라우팅 토큰으로만 명시하므로 Worker Hook이 계획된 담당자와 페르소나를 선택합니다. `Project:`·`Agent:` 같은 레이블은 그 자체가 빈 선택 토큰으로 읽혀 경고가 나고, 구현 가능 Agent는 읽기 전용 coordinator로 낮아지므로 쓰지 않습니다.

Worker와 Coordinator는 다음 보고 경계를 지켜야 합니다.

- 대상 저장소의 자체 보고 형식보다 spec에 포함된 MAI delegation-result 계약을 우선합니다.
- Worker는 `worker_done` 제목 또는 본문 첫머리에서 spec의 presentation 정보가 지정한 담당 페르소나의 대화 이름(conversation name)으로 자신을 밝히고 해당 페르소나의 말투로 보고합니다. 페르소나 정보가 없으면 등록된 Agent ID로 밝힙니다. 이는 표현 규칙일 뿐 보고서 JSON의 식별자 필드나 상태를 바꾸지 않습니다.
- 예제의 모든 교체 마커를 관찰한 같은 타입의 값으로 바꾸고, 실제 상태를 선택합니다. 마커가 중첩 필드에 하나라도 남으면 보고서 전체가 잘못된 것으로 처리됩니다.
- 필수 최상위 필드를 모두 유지하고 Schema의 선택 필드만 추가합니다. 식별자와 `scope`는 요청과 같아야 하며 알 수 없는 필드는 허용하지 않습니다.
- 보고서는 Worker Worktree의 무시되는 scratch 경로나 OS 임시 디렉터리에 두고 커밋하지 않습니다. spec의 표준 라이브러리 전용 사전 검사를 실행한 뒤 `worker_done`에 명시적으로 연결합니다.
- 수동 게이트는 보고서 상태를 임의로 완료로 바꿔 해제하지 않습니다. 실제 검증·변경 근거가 없거나 Dispatch 추적 근거만 있으면 완료로 수락하지 않습니다.
- `ingest-orca-result`는 receipt의 body를 결과 요약으로 신뢰하지 않고 `reportPath`도 자동으로 따라가지 않습니다. Coordinator가 검토한 파일만 `--report`로 전달합니다.

## Codex Adapter

공통 계약은 Runtime 독립을 목표로 하지만 현재 제공하는 실행 연결은 Codex CLI용 Codex Adapter입니다. 다른 Runtime을 현재 지원한다고 간주하지 않습니다.

Codex Adapter의 구성은 다음과 같습니다.

- .codex/config.toml은 Codex CLI의 안정화된 `multi_agent_v2` 기능과 Agent별 설정 파일을 등록합니다.
- .codex/agents/*.toml은 Role별 전문 지침을 제공합니다.
- .codex/hooks.json은 UserPromptSubmit 이벤트를 adapters/codex/route_agent.py에 연결합니다.
- Hook은 Registry에 근거한 라우팅 선택과 작은 세션 상태를 만들고, 공유·개인 페르소나 설정의 표현 정보를 Codex 추가 Context로 반환합니다.
- Hook은 저장소 밖의 개인 프로젝트 오버레이를 읽어 Registry 라우트와 합치고(없으면 빈 오버레이, 잘못되면 차단), Context에 `project_id`, `project_status`와 오버레이 `constraints`만 추가합니다. 경로, 저장소, Runtime 식별자와 페르소나 출처는 전달하지 않습니다. 오버레이의 `runtime` 블록(Orca 공급자, Agent 종류, Workspace 정책)은 현재 저장·검증만 하며 이 Adapter가 사용하지 않습니다.
- Hook은 이벤트의 절대 `cwd`로 경로가 선언된 Project 라우트(오버레이 `worktree_roots` 포함)를 찾고, 라우트 상태를 세션과 작업 디렉터리 범위로 분리합니다. 실제 Codex Host가 전달하는 `cwd` 값과 디렉터리 이동 시 동작은 수동 확인 대상입니다.

공유 페르소나 설정은 저장소의 `.agents/persona-settings.json`에서 간단한 표현 기본값을 읽고 개인 설정은 저장소 밖의 사용자 설정 경로에서 읽습니다. 상세한 인물 정보와 관계는 개인 설정에서만 전달하며 원본 경로·해시는 모델 Context에 포함하지 않습니다. 개인 파일은 POSIX에서 0600, 상위 디렉터리는 0700 권한이어야 합니다. 개인 설정 경로를 찾을 수 없으면 개인 설정 없이 공유 기본값을 사용합니다. 파일이 있으나 형식이나 권한이 잘못된 경우 Hook은 안전하게 차단합니다. 페르소나 적용 순서는 [Agent 설정](agent-configuration.md)에 정의되어 있습니다.

Hook이 하위 Agent 실행, 모델 선택, 플랫폼 권한 또는 독립적인 사용자 화면 발화를 강제하지는 않습니다. 실행을 입증하는 Runtime 결과가 없으면 Coordinator는 계획 또는 보류로 보고해야 합니다.

### UserPromptSubmit 라우팅 경고와 차단

Hook은 프롬프트 토큰의 형식·해석 문제와 권한·안전 문제를 구분합니다. 프롬프트는 한 번만 조각으로 나눕니다. 구분자는 공백, `,`·`;`, 따옴표(`'`·`"`)와 backtick, ASCII 제어 문자, 그리고 Unicode 범주 C(제어·서식 문자. 예: U+200B 같은 zero-width 문자, U+FEFF)와 Z(구분자)에 속한 모든 비ASCII 문자입니다. 각 조각에서 토큰 접두사(종류 단어는 ASCII 대소문자 무시로 비교)를 순서대로 살펴 토큰 경계에 있는 첫 접두사 하나만 토큰으로 읽고, 조각의 나머지를 그 값으로 취급해 내부를 해석하지 않습니다. 그보다 앞에서 앞 글자(영숫자, `_`, `.`, `-`)에 붙은 접두사(예: 종류 단어로 끝나는 일반 단어, 객체 속성, 이메일, URL 경로)는 토큰이 아니므로 경고·degraded mode·hold 검사 없이 건너뛰고, 같은 조각의 다음 경계 접두사를 계속 찾습니다. 붙은 조각은 선택이 되지 않으므로 권한을 더하지 못하고, 계속 찾으므로 뒤의 실제 토큰을 숨기지도 못합니다. 경고, degraded mode와 hold 검사는 경계에 있는 명시적 토큰 문법에만 적용됩니다. URL scheme이나 `10:30` 같은 일반 콜론 단어도 경고하지 않습니다. 값이 비어 있는 접두사도 형식 오류 경고를 냅니다. 따옴표, inline code, fenced block은 토큰을 숨기거나 바꾸지 않으며, 그 안의 선택도 일반 텍스트와 똑같이 읽습니다. 따라서 한 토큰 값 안의 글자는 어떤 종류의 다른 토큰으로도 해석되지 않습니다. ASCII가 아닌 값은 대소문자 변환 전에 형식 오류로 거부하고(유니코드 소문자 변환이 KELVIN SIGN 같은 유사 문자를 ASCII로 바꾸기 때문), ASCII 값만 소문자로 정규화합니다. 64개 상한은 해석 가능한 후보(가용 Agent, 등록 Project, 해석된 Role)에만 적용하므로 사용할 수 없는 값을 앞에 많이 넣어도 유효한 선택이 밀려나지 않습니다. 초과분은 경고 후 무시하고, hold 검사는 등록된 모든 값을 봅니다. 형식이 잘못됐거나 해석할 수 없는 토큰을 먼저 개별적으로 제외한 뒤, 같은 선택 종류에 해석 가능한 값이 둘 이상 남으면 그 종류 전체를 무시합니다. 따라서 잘못된 토큰 옆의 유효한 토큰은 계속 적용되며, hold Project의 구현 가능 Agent 요청을 가리지 못합니다.

| 분류 | 조건 | Hook 결과 |
| --- | --- | --- |
| 경고 | Agent·Role·Project 선택 값이 식별자 형식이 아니거나 ASCII가 아님 | 해당 토큰만 무시하고 토큰이 없던 것과 같은 라우트로 계속함 |
| 경고 | 한 종류에 해석 가능한 서로 다른 후보가 64개를 넘음 | 초과분을 선택에서 제외함 |
| 경고 | 같은 선택 종류에 서로 다른 유효·해석 가능 값이 둘 이상 남음 (hold 대상에서 그중 구현 가능 Agent가 없을 때) | 해당 선택 종류 전체를 무시함 |
| 경고 | Agent가 미등록이거나 Runtime Binding이 비활성·불완전함 | 해당 Agent 선택 토큰만 무시함 |
| 경고 | Project가 미등록이거나 명시한 Project가 `inventory_only`임 | 해당 Project 선택 토큰만 무시함 |
| 경고 | Role에 활성 Agent가 없거나 여러 활성 Agent가 연결됨 | 해당 Role 선택 토큰만 무시함 |
| 경고 | 지원 Agent가 잘못됐거나 사용할 수 없거나 중복이거나 활성 Agent와 같음 | 잘못된 지원 항목만 제거하고 나머지는 유지함 |
| 차단 | hold Project에서 명시 Agent·Role·지원 Agent·연속성 또는 작업 디렉터리 라우트가 구현 가능 Agent에 도달함 | 프롬프트 전체 차단 |
| 차단 | hold 대상에서 상충하거나 모호해 무시될 Agent·Role·Project 그룹 안의 유효·해석 가능 값 하나라도 구현 가능 Agent를 가리킴 | 프롬프트 전체 차단 |
| 차단 | hold 대상에서 등록됐지만 Binding이 비활성·불완전한 구현 가능 Agent를 명시 Agent·Role·지원 Agent로 지정 | 프롬프트 전체 차단 (active 대상에서는 경고 후 무시) |
| 차단 | Registry·프로젝트 오버레이·페르소나·라우트 상태가 잘못됐거나 안전하지 않음 | 프롬프트 전체 차단 |
| 차단 | 작업 디렉터리 identity 해석 실패·동일 깊이 중복 매칭 또는 Hook 입력 형식 오류 | 프롬프트 전체 차단 |

**Degraded mode.** 경고가 하나라도 생기면(무시·제거·상한 초과 포함) 최종 라우트의 활성 Agent와 지원 Agent는 구현 가능 Agent(`write_workspace`·`write_external`·`deploy`)일 수 없습니다. 해석 결과가 그런 Agent를 포함하면 활성 Agent를 Registry 기본 Agent(coordinator, 읽기 전용)로 바꾸고 구현 가능 지원 Agent를 제거하며, `route_source=degraded`와 고정 경고를 추가합니다. 이 턴은 저장된 라우트 상태를 바꾸지 않으므로 다음의 깨끗한 프롬프트는 이전과 똑같이 동작합니다. hold 차단은 degraded mode보다 먼저 적용되어 차단으로 끝납니다. 유효한 토큰만 있는 프롬프트의 동작은 바뀌지 않습니다.

경고는 Codex CLI 0.172.0에서 확인한 `hookSpecificOutput.additionalContext`에 고정된 `Routing warning` 문장으로만 추가합니다. 프롬프트, 토큰 값, 경로, 저장소 이름과 개인 식별자는 포함하지 않습니다. `dispatch-plan`은 프롬프트 토큰을 파싱하지 않으므로 이 동작 변경의 영향을 받지 않습니다.

## 사용자 범위 Route Hook

저장소의 `.codex/hooks.json`은 MAI 체크아웃 안에서 시작한 Codex 프로젝트에만 적용됩니다. 다른 저장소에서 연 세션도 같은 개인 프로젝트 오버레이와 작업 디렉터리 라우팅을 사용해야 한다면, 사용자가 검토한 작은 Wrapper를 사용자 범위 UserPromptSubmit Hook으로 등록할 수 있습니다. 공개 저장소에는 사용자 경로나 사용자 Hook 설정을 커밋하지 않습니다.

기본 Wrapper는 `adapters/codex/global_route_hook.py`입니다. Codex와 Claude Code는 UserPromptSubmit 입력(`session_id`, `cwd`, `prompt`)과 출력(`hookSpecificOutput.additionalContext`, `decision: block`) 형식이 같아 같은 Wrapper와 Adapter를 씁니다. 다음 명령으로 설치합니다(macOS·Linux).

    python -m agent_runtime install-codex-hook            # 설치 또는 갱신
    python -m agent_runtime install-codex-hook --check    # 쓰기 없이 상태만 확인, 미설치·구버전이면 종료 코드 1
    python -m agent_runtime install-claude-hook           # Claude Code 사용자 settings.json에 설치 또는 갱신
    python -m agent_runtime install-claude-hook --check

설치 명령은 Wrapper를 저장소 밖 개인 설정 디렉터리의 `tools/global_route_hook.py`에 0600(디렉터리 0700)으로 복사하고 이 체크아웃의 절대 경로를 Wrapper 안에만 기록합니다. 그다음 Codex 사용자 `hooks.json`(기본 `CODEX_HOME` 또는 `~/.codex`, `--codex-home`으로 변경)에 이 Wrapper를 실행하는 UserPromptSubmit 그룹이 없을 때만 그룹을 맨 뒤에 추가합니다. 기존 그룹의 순서와 위치를 바꾸지 않아 기존 Hook의 신뢰 기록이 유지되며, 변경 전 `hooks.json.mai-backup-<시각>` 백업을 남깁니다. 이미 등록돼 있으면 Wrapper 파일만 갱신합니다. 명령 문자열이 같으므로 Wrapper만 바뀐 경우에는 신뢰를 다시 요청하지 않을 수 있습니다. Codex 신뢰 상태는 편집하지 않으므로, 새로 등록한 뒤에는 대화형 Codex 세션을 한 번 열어 Hook을 검토하고 신뢰합니다. 제거는 `hooks.json`에서 해당 그룹을 직접 지우면 됩니다. 뒤쪽 그룹의 위치가 바뀌면 그 그룹의 신뢰를 다시 요청받을 수 있습니다. Windows는 아직 지원하지 않습니다.

`install-claude-hook`은 같은 Wrapper를 Claude Code 사용자 설정(`CLAUDE_CONFIG_DIR` 또는 `~/.claude`, `--claude-config-dir`로 변경)의 `settings.json`에 `python3 "<Wrapper>" --host claude` 명령으로 추가합니다. 다른 설정과 기존 Hook 그룹은 그대로 두고, Claude Code가 문서화한 필드(`type`, `command`, `timeout: 20`, `onFailure: "block"`)만 씁니다. `onFailure: "block"`(Claude Code 2.1.295 이상)은 Hook이 시작되지 않거나 시간 초과·잘못된 출력일 때 프롬프트를 진행하지 않게 해 Wrapper의 fail-closed 위임과 맞춥니다. MAI 체크아웃이나 Adapter가 없을 때 Wrapper가 출력 없이 성공 종료하는 fail-open은 실패가 아니므로 그대로입니다. 쓰기 직전에 파일을 다시 읽어 그 사이 다른 도구가 바꾼 내용 위에 추가하고, 쓰는 도중 파일이 또 바뀌면 아무것도 쓰지 않고 다시 실행하라고 거부합니다. 설정 파일이 심볼릭 링크이면 링크를 유지한 채 대상 파일에 씁니다. 등록 여부는 명령을 인자 단위로 비교해 Wrapper 경로와 `--host claude`가 정확히 같고 `timeout: 20`, `onFailure: "block"`을 가진 항목만 인정합니다. 예전 형식 항목(예: `onFailure` 없음)은 새로 추가하지 않고 그 자리에서 갱신합니다. 설치는 계획 결과와 상관없이 항상 최신 파일을 기준으로 판단하므로 그 사이 지워진 Hook도 다시 추가합니다. 다른 도구는 이 파일에 잠금을 쓰지 않으므로, 마지막 비교와 교체 사이의 아주 짧은 구간에 다른 도구가 쓴 내용은 덮어쓸 수 있습니다. 교체 뒤 다시 읽어 결과가 다르면 오류로 알립니다. 변경 전 `settings.json.mai-backup-<시각>` 백업을 남깁니다. MAI 저장소에는 프로젝트 수준 Claude Hook이 없으므로 `--host claude` Wrapper는 MAI 체크아웃 안에서도 Adapter에 위임합니다. Claude Code는 설정 파일 변경을 보통 파일 감시로 자동 반영합니다. Hook이 실행되지 않으면 새 세션을 시작합니다. Orca가 시작하는 Claude Worker도 같은 사용자 설정을 쓰면 같은 Hook이 적용됩니다.

Wrapper의 동작 경계는 다음과 같아야 합니다.

1. Codex 기본 모드에서는 현재 작업 디렉터리가 MAI 체크아웃 또는 그 하위이면 아무 출력 없이 성공 종료해 프로젝트 로컬 Hook과 중복 실행하지 않습니다. `--host claude` 모드는 프로젝트 로컬 Claude Hook이 없으므로 이 생략을 하지 않습니다. 정해진 인자(없음 또는 `--host claude`) 외의 인자로 실행되면 차단 결정을 냅니다.
2. MAI 체크아웃 또는 `adapters/codex/route_agent.py`를 찾을 수 없으면 아무 출력 없이 성공 종료합니다. 이 fail-open은 프레임워크가 설치되지 않았다는 이유로 모든 Codex 프롬프트를 막지 않기 위한 설치 경계입니다.
3. MAI가 있으면 표준 입력을 그대로 해당 Adapter에 전달하고 표준 출력을 그대로 반환합니다. Adapter가 실패하거나 시간 초과·빈 출력이면 차단 결정으로 바꿉니다. Adapter가 시작된 뒤 Registry, 개인 파일, 라우트 상태나 Hook 입력이 안전하지 않을 때의 fail-closed 동작은 완화하지 않습니다.
4. Wrapper는 프롬프트를 기록하거나 개인 파일을 복사하지 않고, MAI를 자동으로 내려받거나 갱신하지 않으며, 고정된 로컬 체크아웃만 사용합니다.

사용자 범위 Hook을 새로 추가하거나 바꾼 뒤에는 Codex가 표시하는 Hook과 명령을 검토하고 각 프로젝트에서 신뢰를 다시 설정해야 합니다. 중첩 Git 저장소는 바깥 저장소의 신뢰를 자동으로 상속한다고 가정하지 말고 각각 신뢰를 확인합니다. 사용자 설정 형식은 설치한 Codex CLI 버전의 안내를 따르며, Wrapper와 MAI 체크아웃을 먼저 읽은 뒤에만 활성화하세요.

## 프로젝트 신뢰 및 운영체제

프로젝트 로컬 Hook과 사용자 범위 Hook은 Codex에서 해당 프로젝트의 신뢰가 설정된 뒤에만 실행될 수 있습니다. 신뢰 확인 전에 .codex 설정, Wrapper와 Hook 코드를 직접 검토하세요. 중첩 Git 저장소는 각각 별도 프로젝트로 신뢰를 요구할 수 있습니다.

Core 코드는 표준 Python 경로 API를 사용합니다. 저장소의 검증 이력과 OS 지원 범위는 `.codex/PROJECT_PROFILE.md`를 기준으로 합니다. Hook은 POSIX 환경에서 임시 상태 경로, 라우팅 상태 및 개인 페르소나 파일 모드를 확인합니다. Windows ACL은 이 코드에서 직접 검사하지 않습니다. CI의 `validate-windows` Job이 Windows에서 같은 테스트와 저장소 검사를 실행합니다. POSIX 권한·descriptor·심볼릭 링크 테스트와 `install-codex-hook` 테스트는 건너뛰며, Windows에서 `install-codex-hook`은 아무것도 쓰지 않고 거부합니다. Hook과 CLI 출력은 운영체제 기본 인코딩과 무관하게 UTF-8로 씁니다.

실제 Codex CLI 0.172.0 Host에서는 명시 선택, 같은 세션·작업 디렉터리의 연속성, 명시 프로젝트 선택, `hold` 차단이 모델 실행 전에 일어나는지, 자리표시자 선택이 차단 대신 경고되는지를 확인했습니다. 차단 사유가 interactive TUI에서 어떻게 표시되는지는 확인하지 않았고, 실제 하위 Agent 실행과 Windows 환경도 별도 검증 대상으로 남습니다. 상세 표는 [마이그레이션 보고서](migration-report.md#설치-및-검증)에 있습니다.

## Adapter 계약

향후 Adapter는 Core 계약을 그대로 소비하고 다음 경계를 지켜야 합니다.

- 외부 쓰기는 기본 비활성화하고 명시적 실행 승인과 별도 권한을 확인합니다.
- 실제 Runtime 실행 여부와 실행 ID를 결과 계약에 전달합니다.
- 미실행 Agent를 실행된 것처럼 표시하지 않습니다.
- 검증 실패, Timeout, 부분 완료 및 수동 게이트를 명확히 구분합니다.
- 대화 Transcript와 비밀정보를 공통 상태 저장소에 기록하지 않습니다.
- 로컬 또는 합성 Fixture로 검증할 수 있도록 실제 외부 서비스 호출을 분리합니다.

다른 플랫폼 연결은 현재 구현되어 있지 않습니다. 새 Adapter는 요구사항, 권한, 상태 모델과 테스트 방법을 별도로 설계한 뒤 추가해야 합니다.
