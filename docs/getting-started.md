# 빠른 시작

## Core 검증

Python 3.10 이상이 설치된 환경에서 저장소 루트로 이동한 뒤 다음을 실행합니다. 패키지 설치와 외부 자격 증명은 필요하지 않습니다.

    python -m agent_runtime validate
    python -m agent_runtime validate-personas
    python -m unittest discover -s tests -v
    python scripts/validate_repo.py

첫 명령은 공통 Agent Registry의 필수 필드와 제한을 확인합니다. 페르소나 검증은 공유 설정과 기본 경로에 있는 개인 설정(파일이 있으면)을 읽습니다. 개인 설정 파일 생성은 `python -m agent_runtime init-personal-personas`로 시작할 수 있습니다. 이 명령은 빈 파일만 생성하고 기존 파일은 덮어쓰지 않습니다. 테스트는 합성 계약과 로컬 상태를 사용하며 실제 외부 서비스를 호출하지 않습니다.

## Codex CLI 설정 확인

저장소의 .codex/config.toml은 안정화된 `multi_agent_v2` 기능을 켜고 Coordinator와 필요한 전문 Agent 정의를 연결합니다. .codex/hooks.json은 Codex의 UserPromptSubmit Hook을 adapters/codex/route_agent.py에 연결합니다. Codex는 새 Hook이 있는 프로젝트의 신뢰를 요구합니다. 처음 신뢰를 허용하기 전에 설정과 Hook 코드를 검토하세요.

MAI 체크아웃 밖에서 연 Codex 세션에도 라우팅을 적용하려면 `python -m agent_runtime install-codex-hook`으로 사용자 범위 Wrapper를 설치합니다. 기존 사용자 Hook은 그대로 두고 그룹 하나만 추가하며, 설치 뒤 Codex에서 새 Hook을 신뢰해야 합니다([사용자 범위 Route Hook](runtime-adapters.md#사용자-범위-route-hook)).

환경에서 Codex CLI가 지원되는지 확인하고, 프로젝트 설정에서 strict config 검사를 실행합니다. 현재 자동 검사만으로는 실제 대화 화면에서의 신뢰 승인, 하위 Agent 실행, 대화 전환 또는 발화 표시를 증명하지 못합니다. 이 검증은 Codex를 실행하는 각 환경에서 별도로 확인해야 합니다.

프로젝트 로컬 Hook은 MAI 체크아웃 안에서 연 세션에만 적용됩니다. 다른 작업 저장소에서도 개인 프로젝트 오버레이와 작업 디렉터리 라우팅을 사용하려면 [사용자 범위 Route Hook](runtime-adapters.md#사용자-범위-route-hook)의 Wrapper 경계를 따르세요. Codex의 프로젝트 신뢰는 Wrapper를 추가한 뒤 다시 확인해야 하며, 중첩 Git 저장소는 바깥 저장소의 신뢰를 상속한다고 가정하지 않습니다.

## Agent와 프로젝트 등록

공통 Agent는 .agents/registry.json에 등록하고 실제 Codex 실행 설정은 .codex/agents/<agent_id>.toml에 연결합니다. Registry에 에이전트만 추가했다고 Runtime이 지원하는 Agent 수나 동시 실행 수가 늘어나지는 않습니다. 두 제한을 구분하고 실제 Runtime에서 확인하세요.

공유 가능한 범용 프로젝트 라우트는 project_routes에 등록합니다. 작업 디렉터리 기반 선택이 필요하면 라우트를 `agent_id`와 `path`를 가진 객체로 적습니다([Agent 설정](agent-configuration.md) 참고). 기본 Registry의 project_routes는 비어 있습니다. 실제 저장소 이름, 절대 경로, 프로젝트 상태와 프로젝트별 페르소나 배정은 사용자 설정 디렉터리의 개인 프로젝트 오버레이에 둡니다. `python -m agent_runtime init-project-overlay`로 빈 파일을 만들고 `python -m agent_runtime validate-project-overlay`로 검사합니다. .agents/project-overlay.personal.example.json은 합성 예제이며 실제 값을 넣지 않습니다.

오버레이의 `active` 프로젝트는 담당 Agent로 라우팅됩니다. `hold` 프로젝트는 읽기 전용 보류 담당자를 사용하고 구현 가능 Agent 도달을 차단합니다. `inventory_only` 프로젝트는 목록과 경로 경계만 유지하고 라우팅 대상이 되지 않습니다. 프로젝트별 페르소나 배정은 개인 Agent·Role 배정보다 높은 표현 계층이지만 권한을 바꾸지 않습니다. `validation`, `manual_gates`와 `runtime`은 Orca 계획에 반영되지만 Core가 명령을 실행하거나 수동 게이트를 해제하지는 않습니다.

## 라우팅 토큰

사용자 요청에 명시 토큰을 넣을 수 있습니다.

- @agent:reviewer는 특정 Agent ID를 선택합니다.
- role:validator는 활성 Validator가 하나일 때 해당 역할을 선택합니다.
- project:sample-project는 해당 프로젝트에 연결된 Agent를 선택합니다.
- support:agent:researcher는 추가 지원 Agent를 요청합니다.

라우팅은 요청을 분류하고 Runtime에 전달할 Context를 만듭니다. 형식이 잘못됐거나 해석할 수 없는 선택, 미등록·사용 불가 대상과 상충하는 선택은 경고 후 무시합니다. 경고가 있는 턴이 구현 가능 Agent에 도달하려 하면 읽기 전용 기본 담당자로 낮추고 그 턴의 상태를 저장하지 않습니다. `hold`의 구현 금지, 안전하지 않은 Registry·개인 파일·상태, 모호한 작업 디렉터리와 잘못된 Hook 입력은 계속 차단합니다. Codex가 실제로 Agent를 호출하지 않았으면 결과 계약에는 실행되지 않은 것으로 기록해야 합니다.

같은 세션에서도 작업 디렉터리가 바뀌면 새 라우트 상태 범위를 사용합니다. 명시 선택, 같은 세션·디렉터리의 연속성, 작업 디렉터리 프로젝트, 기본 담당자 순서와 상세 경고 표는 [Runtime Adapter](runtime-adapters.md#userpromptsubmit-라우팅-경고와-차단)를 확인하세요.

## Orca 위임

개인 오버레이의 프로젝트에 Orca Runtime, 검증 명령과 수동 게이트를 설정합니다. Orca 실행 파일은 `ORCA_CLI_COMMAND`(Orca 터미널에서는 자동 설정) 또는 `--orca <절대 경로>`로 지정합니다. Repo ID는 `orca repo list --json`으로 확인합니다.

1. 먼저 `--execute` 없이 실행해 계획과 실행할 명령을 확인합니다. 파일을 쓰지 않고 Orca도 실행하지 않습니다.

       python -m agent_runtime delegate start --project sample-project --role validator --objective-file objective.txt --task-id 20260101-sample --orca-repo-id <repoId>

2. 같은 명령에 `--execute`를 붙여 Worker를 시작하고 턴을 끝냅니다. 같은 task_id는 다시 쓸 수 없습니다.
3. Orca가 `worker_done`으로 깨우면 payload의 보고서 경로를 확인한 뒤 마무리합니다. 결과가 수락되면 Worker와 깨끗한 새 Worktree를 정리합니다(`--cleanup keep`으로 끔).

       python -m agent_runtime delegate finish --task-id 20260101-sample --report <보고서>

4. `python -m agent_runtime delegate status`로 실행 기록과 확인이 필요한 Task(`attention`), 다음 명령(`next`)을 봅니다. `--offline`은 Orca를 조회하지 않습니다.

### 저수준 명령: 계획과 결과 수집

위 흐름 없이 직접 다루려면 다음 명령을 씁니다. 이 명령들은 Orca를 시작하지 않습니다.

    python -m agent_runtime dispatch-plan --project sample-project --role implementer --objective-file objective.txt --task-id sample-task

필요하면 저장소 밖의 새 개인 디렉터리를 `--output-dir`로 지정해 delegation-request.json, task-spec.txt와 dispatch-plan.json을 만들 수 있습니다. 기존 파일은 덮어쓰지 않으며 세 파일 생성은 트랜잭션이 아닙니다. 일부만 만들어졌다면 새 출력 디렉터리를 사용하세요. Coordinator는 계획의 제안 명령, Repo 식별자 또는 기존 Worktree 선택자, 작업 범위와 수동 게이트를 검토한 뒤 별도의 orchestration 도구로 실행합니다.

Worker receipt와 선택적 결과 보고서를 수집할 때는 다음 형식을 사용합니다.

    python -m agent_runtime ingest-orca-result --request delegation-request.json --worker-done worker_done.json --report delegation-result.json

Worker 보고서는 spec에 포함된 MAI delegation-result 예제를 실제 값으로 모두 교체하고, 허용된 필드와 실제 상태를 사용하며, 작업 근거와 검증 결과를 포함해야 합니다. 보고서는 무시되는 scratch 경로나 임시 디렉터리에 두고 커밋하지 않습니다. 수집기는 `reportPath`를 자동으로 읽지 않으며, 실행 사실과 작업 근거가 없거나 Dispatch 추적 정보만 있는 완료 주장을 수락하지 않습니다. 자세한 계약과 상태 매핑은 [Orca 계획 및 수집](runtime-adapters.md#orca-계획-및-수집)에 있습니다.

## 작업 결과 및 복구

업무 위임에는 버전이 지정된 Task/Result 계약을 사용하고 실제 검증 명령과 결과 HEAD를 근거로 보관합니다. 검증이 불가능하거나 재시도 상한을 넘으면 상태를 HOLD로 유지하고 복구 조건을 제시합니다. 사용자 설정이나 외부 시스템을 변경하는 일은 공통 Core의 자동 실행으로 처리하지 않습니다.
