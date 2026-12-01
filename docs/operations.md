# MAI 운영 계층 사용 안내

MAI 메인 세션 하나에서 여러 프로젝트와 전문 에이전트에게 업무를 지시하고, 진행 상황과 결과를 받는 방법입니다. 워커 실행·작업 공간·세션은 Orca가 맡고, MAI 운영 계층은 업무 대기열, 담당자 선정, 승인, 기억, 보고를 맡습니다.

## 구성

| 구성 요소 | 위치 | 역할 |
| --- | --- | --- |
| 운영 명령 | `python -m agent_runtime mai ...` 또는 `./scripts/mai ...` | 사용자 대면 단일 진입점 |
| 메인 세션 명령 | `.claude/commands/mai.md` (Claude Code `/mai`) | 메인 세션이 운영 명령을 쓰는 순서 |
| 에이전트·프로젝트 운영 설정 | 저장소 밖 `ops-config.json` | 이름·별칭·스킬·런타임·동시 실행 한도 |
| 업무 대기열·승인·이벤트 | 저장소 밖 `ops/ops.db` (SQLite) | 재시작해도 유지되는 상태 |
| 계층형 기억 | 저장소 밖 `ops/memory/<scope>/<key>.jsonl` | user·org·agent·project·task 기억 |
| 워커 실행 기록 | 저장소 밖 `runs/<task>-a<n>/` | 기존 `delegate` 실행 기록 |
| 상시 실행 | `deploy/launchd/*.plist.template` | 출근 중 무인 실행 |

저장소 밖 기본 경로는 macOS에서 `~/Library/Application Support/MultiAgentIndustry/`입니다. `MULTI_AGENT_INDUSTRY_OPS_CONFIG`, `MULTI_AGENT_INDUSTRY_OPS_DIR`로 바꿀 수 있고, 두 경로 모두 MAI 체크아웃 안을 거부합니다.

## 처음 설정

1. 기존 설정을 검사합니다.

        python -m agent_runtime validate
        python -m agent_runtime validate-project-overlay

2. 운영 설정을 만듭니다. [예제](../.agents/ops-config.example.json)를 저장소 밖으로 복사한 뒤 에이전트와 프로젝트를 채웁니다. 파일과 디렉터리는 본인만 읽을 수 있어야 합니다.

        DIR="$HOME/Library/Application Support/MultiAgentIndustry"
        mkdir -p "$DIR" && chmod 700 "$DIR"
        cp .agents/ops-config.example.json "$DIR/ops-config.json" && chmod 600 "$DIR/ops-config.json"

   설정 파일이 없으면 Agent Registry의 역할(implementer, validator 등)을 그대로 에이전트로 사용합니다.

3. Orca 실행 파일 경로를 지정하고 환경을 점검합니다.

        export ORCA_CLI_COMMAND=/절대/경로/orca
        ./scripts/mai doctor

   `orca_projects_missing_repo_id`에 프로젝트가 나오면 운영 설정의 `projects.<id>.orca_repo_id`에 Orca 저장소 ID를 넣습니다.

## 학생(에이전트) 등록

`ops-config.json`의 `agents`에 항목을 추가하면 됩니다. 프레임워크 코드는 바꾸지 않습니다.

    "sample-developer": {
      "display_name": "Developer",          // 대화에서 부르는 이름
      "aliases": ["개발자"],                  // 다른 호칭
      "role": "implementer",                 // Agent Registry 역할 (권한은 역할이 결정)
      "skills": ["개발", "트래커"],            // 이름 없이 지시할 때 담당자 선정 키워드
      "persona_profile": null,               // 개인 페르소나 설정의 profile_id (표현만)
      "default_runtime": "claude",           // claude | codex
      "fallback_runtime": "codex",           // 실패·사용량 한도 시 다음 시도
      "projects": ["*"],                     // 접근 가능 프로젝트
      "enabled": true,
      "max_concurrent": 1,
      "main_session": false                  // true면 메인 세션이 직접 처리
    }

페르소나는 이름과 말투만 정합니다. 권한은 `role`이 Agent Registry를 통해 결정하므로, 같은 학생이 업무에 따라 Claude Code와 Codex를 바꿔 쓰고, 여러 학생이 같은 런타임을 독립 컨텍스트로 쓸 수 있습니다. 실제 이름·말투·관계 설정은 개인 페르소나 설정(`init-personal-personas`)과 개인 운영 설정에만 두고 공개 저장소에는 넣지 않습니다.

`./scripts/mai agents`로 등록 결과와 에이전트별 완료 이력을 확인합니다.

## 프로젝트 등록

1. 개인 프로젝트 오버레이(`init-project-overlay`)에 경로, 저장소, 담당자, 검증 명령, 상태(`active`·`hold`·`inventory_only`), `runtime.provider: "orca"`를 등록합니다. 자세한 항목은 [Agent 설정](agent-configuration.md#개인-프로젝트-오버레이)에 있습니다.
2. `ops-config.json`의 `projects`에 같은 ID로 별칭과 `orca_repo_id`를 추가합니다.

        "sample-project": { "aliases": ["샘플 프로젝트"], "orca_repo_id": "...", "serialize_writes": true }

3. `./scripts/mai projects`에서 `Orca 실행 가능`으로 보이는지 확인합니다.

정책 우선순위는 높은 것부터 다음과 같습니다. 프로젝트 저장소의 AGENTS.md·CLAUDE.md·브랜치 보호 → 개인 오버레이의 constraints·manual_gates → MAI 전역 정책(승인 범주, 동시 실행 한도). 오버레이의 `hold` 프로젝트는 구현 가능 에이전트에게 배정되지 않습니다.

## 자연어 업무 지시

    ./scripts/mai ask "데브에게 트래커 앱을 업데이트하라고 해줘" --tick
    ./scripts/mai ask "QA에게 개발 결과를 검증하라고 해줘"
    ./scripts/mai ask "트래커 기능을 구현하고 교차 검증해줘"      # 구현(Claude) → 검증(Codex), 의존성 자동 연결
    ./scripts/mai ask "지금 학생들이 무슨 일을 하고 있는지 알려줘"  # 현황
    ./scripts/mai ask "오늘 완료된 업무를 보고해줘"               # 일일 보고
    ./scripts/mai ask "..." --dry-run --json                     # 접수하지 않고 배정 계획만 확인

해석 규칙은 결정적입니다. 이름·별칭이 있으면 그 에이전트, 없으면 스킬 키워드와 역할 키워드로 선정합니다. 프로젝트 별칭이 있고 그 프로젝트가 Orca 실행 가능이면 `execution=orca`, 아니면 메인 세션이 직접 처리하는 `execution=main`입니다. 같은 문장을 같은 날 다시 보내면 업무를 중복 생성하지 않습니다.

메인 세션(LLM)이 해석을 바로잡아야 할 때는 구조화 명령을 씁니다.

    ./scripts/mai submit --agent sample-developer --project sample-project --objective "..." --depends-on <id>

## 실행과 결과 수집

- `mai tick`: 의존성이 풀린 업무를 배정하고, 동시 워커 한도·에이전트 한도·같은 프로젝트 순차 실행을 지키며 `delegate start --execute`로 Orca 워커를 시작합니다. 넘치는 업무는 대기열에 남습니다. Orca는 워커 시작을 Orca 터미널이나 에이전트 세션 안에서만 받으므로 `mai tick`은 메인 세션(또는 Orca automation 세션)에서 실행합니다. 밖에서 실행하면 업무가 `차단됨`(`no_active_sender_terminal`)이 되고 시도 횟수는 쓰지 않습니다.
- 개인 설정에서 학생에 `persona_profile`을 지정하면 그 학생의 말투가 워커 지시문과 워커 Hook(`persona:<id>` 토큰)에 함께 적용됩니다. 표현만 바뀌고 역할·권한은 그대로입니다.
- 의존 업무(예: 교차 검증)는 앞 업무 워커의 브랜치에서 시작합니다(`--base-branch`). 그래서 검증 워커가 아직 push하지 않은 구현 커밋을 볼 수 있습니다.
- 실행 중 워커는 주기적으로 조회하지 않습니다(Orca의 폴링 금지 원칙). Orca가 `worker_done`으로 워커를 시작한 세션을 깨우면 그 세션이 결과를 수집합니다. 보고서 경로는 `worker_done` 메시지에만 있습니다. 세션을 다시 열었을 때만 `mai tick --reconcile`로 한 번 조회해 상태를 맞춥니다.

        ./scripts/mai finish <업무 ID> --report <보고서 경로>

  수락되면 `완료`가 되고 워커와 깨끗한 Worktree를 정리하며, 요약을 에이전트·프로젝트 기억에 남깁니다. 거부되면 `검토 중`에 남습니다.
- 메인 세션 업무: `mai claim <id>` → 직접 처리 → `mai complete <id> --summary "..." --artifact pr=#12 --artifact validation="unittest 291 OK"`

## 승인

결제, 유료 구독, 데이터·중요 파일 삭제, 개인정보·비공개 저장소 공개, 자격 증명 변경, 승인되지 않은 외부 발송, 사용자 변경사항 강제 제거가 문장에 포함되면 해당 업무만 `승인 대기`가 됩니다. 다른 업무는 계속 실행됩니다.

    ./scripts/mai approvals
    ./scripts/mai approve 3      # 대기로 복귀해 다음 tick에서 실행
    ./scripts/mai reject 3       # 취소

키워드는 `ops-config.json`의 `approval_keywords`로 추가합니다. 일반 구현·테스트·커밋·PR·병합은 승인을 요구하지 않습니다.

## 기억

    ./scripts/mai memory add --scope user "보고는 한국어로 짧게" --kind rule
    ./scripts/mai memory add --scope project --key sample-project "배포 전 E2E 필수" --kind decision
    ./scripts/mai memory search "트래커 업데이트" --project sample-project

워커에게는 업무 문장과 겹치는 기억과 `rule`·`decision` 기억만 최대 8개, 3,000자 이내로 붙입니다.

## 상태 확인과 보고

    ./scripts/mai status
    ./scripts/mai report              # 오늘
    ./scripts/mai report --date 2026-12-01 --save
    ./scripts/mai show <업무 ID>       # 이벤트 이력 포함

일일 보고에는 완료 업무, 학생별 활동, 수정된 프로젝트, 커밋·PR, 검증 결과, 미해결 문제, 확인 필요 사항, 다음 권장 작업이 들어갑니다. 진행률은 상태 개수처럼 측정 가능한 값만 표시합니다. 커밋·PR은 `--artifact`나 delegation-result로 기록된 것만 나옵니다.

## 무인 운영 (출근 전)

launchd 프로세스는 Orca 터미널 밖이라 워커를 시작할 수 없습니다(2026-12-01 실제 확인: `no_active_sender_terminal`). 그래서 무인 운영은 두 부분으로 나눕니다.

1. 주기 실행은 Orca automation이 맡습니다. automation은 MAI 체크아웃에서 에이전트 세션을 열고 `/mai` 절차를 실행합니다. 그 세션이 워커를 시작하고 `worker_done`을 받아 결과를 수집합니다. 처음에는 꺼진 상태(`--disabled`)로 만든 뒤 확인하고 켭니다.

        orca repo list --json                      # MAI 저장소 id 확인
        orca automations create --name "MAI 대기열" --trigger "*/30 * * * *" \
            --provider claude --repo id:<MAI repoId> --workspace-mode existing \
            --prompt "/mai 대기열을 처리하고 끝난 업무를 수집해줘" --disabled
        orca automations list
        orca automations run --id <automation id>  # 수동 1회 실행으로 확인
        orca automations edit --id <automation id> --enabled

2. 시스템 잠자기는 LaunchAgent가 막습니다. 템플릿은 `caffeinate -s`만 실행하며, AC 전원이 연결된 동안 시스템 잠자기를 막고 화면은 꺼져도 됩니다. 설치는 사용자가 직접 실행합니다.

        sed -e "s#__HOME__#$HOME#" deploy/launchd/com.multi-agent-industry.mai.plist.template \
            > ~/Library/LaunchAgents/com.multi-agent-industry.mai.plist
        plutil -lint ~/Library/LaunchAgents/com.multi-agent-industry.mai.plist
        launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.multi-agent-industry.mai.plist
        launchctl print gui/$(id -u)/com.multi-agent-industry.mai | grep state
        pmset -g assertions | grep -i PreventSystemSleep

   클램쉘 모드는 외부 디스플레이·전원·입력 장치 조건이 맞아야 깨어 있습니다. 모니터를 끈 상태에서 automation 실행 기록(`orca automations runs --id <id>`)이 계속 쌓이는지 확인합니다. `pmset` 전역 설정은 자동으로 바꾸지 않습니다.

3. 퇴근 후 메인 세션에서 `/mai 오늘 완료된 업무를 보고해줘`로 결과와 승인 대기만 확인합니다.

중지: `orca automations edit --id <id> --disabled`, `launchctl bootout gui/$(id -u)/com.multi-agent-industry.mai`

`mai run`(반복 tick 루프)은 Orca 터미널 안에서만 워커를 시작할 수 있고 완료 보고를 받지 못합니다. 무인 운영에는 쓰지 않습니다.

## 장애 복구

| 상황 | 동작 | 사용자 조치 |
| --- | --- | --- |
| 워커 시작 실패 | 백오프 후 재시도, 두 번째부터 대체 런타임 | 한도 초과 시 `mai show`로 원인 확인 후 `mai retry` |
| 시작 결과 불명(타임아웃) | `차단됨`, 자동 재시도 안 함 (중복 워커 방지) | `orca orchestration worker-list` 확인 후 `mai retry` 또는 `mai cancel` |
| 워커 실패로 종료 | 재시도 정책 적용 | 반복되면 업무 문장 보완 |
| Orca 터미널 밖에서 시작 | `차단됨`, 시도 횟수 미사용 (`no_active_sender_terminal`) | 메인 세션에서 `mai retry` 후 `mai tick` |
| Orca 재시작·네트워크 단절 | `--reconcile` 조회가 상태를 바꾸지 않음 | 복구 후 `mai tick --reconcile` |
| 메인 세션·macOS 재시작 | SQLite 상태 유지 | 메인 세션에서 `mai status` → `mai tick --reconcile` 한 번 |
| 실행 기록 없는 `실행 중` | `차단됨`으로 표시 | Orca 상태 확인 후 `mai retry` |
| 의존 업무 실패·취소 | 후속 업무 `차단됨` | 원인 해결 후 `mai retry` |
| 결과 보고서 거부 | `검토 중` 유지, 정리하지 않음 | 보고서 수정 후 다시 `mai finish` |

같은 업무를 재개해도 완료된 업무는 다시 실행하지 않고(상태 전이 제한), 각 시도는 새 실행 기록 ID(`<업무>-a<n>`)를 써서 중복 dispatch를 막습니다.

## 공개 저장소 보호

    python scripts/check_private_leaks.py            # 추적 파일 전체
    python scripts/check_private_leaks.py --staged   # 커밋 직전

일반 패턴(사용자 홈 경로, 토큰, 개인 키)에 더해 저장소 밖 `private-denylist.txt`(한 줄에 하나: 개인 페르소나 이름, 비공개 프로젝트 ID 등)의 단어를 검사합니다. 출력에는 금지어 자체를 표시하지 않습니다. `.gitignore`만으로 보호된다고 가정하지 않습니다.

## 검증 범위

`tests/test_ops.py`는 가짜 Executor를 쓰는 Mock 테스트입니다. 대기열·배정·재시도·승인·보고 논리를 검증하지만 실제 Orca 워커 실행을 증명하지 않습니다.

### 실제 Orca 인수 테스트 (2026-12-01)

조건: macOS, Orca 1.4.284, Python 3.14. 테스트 전용 비공개 저장소 2개(`mai-sandbox`, `mai-sandbox-2`)만 사용했습니다. 메인 세션은 Orca 안의 Claude Code 세션입니다. 소요 시간은 접수부터 결과 수집까지입니다.

| 시나리오 | 구분 | 결과 | 근거 |
| --- | --- | --- | --- |
| A 단일 학생 | 실제 | 통과 | `mai ask "<학생>에게 mai-sandbox README에 날짜를 추가하라고 해줘" --tick` → Claude 워커 1개 → `worker_done` → `mai finish` 완료. 약 4초 만에 시작함. 첫 실행에서 페르소나가 다른 학생으로 표시되는 버그를 찾아 수정함 |
| B 병렬 | 실제 | 통과 | 서로 다른 저장소의 워커 2개가 서로 다른 worktree에서 동시에 실행됨. 둘 다 완료하는 데 약 69초 걸림 |
| C 복수 모델 | 실제 | 통과 | "…divide 기능을 구현하고 교차 검증해줘" → Claude 구현 워커 완료 → 의존 업무로 Codex 검증 워커가 구현 브랜치에서 시작(`--base-branch`) → VALIDATION_PASS. 약 120초 걸림 |
| D 외부 프로젝트 | 실제 | 통과 | MAI 체크아웃의 메인 세션에서 프로젝트 별칭만 넣어 지시함("샌드박스2 README에 … 추가하는 문서 업데이트를 구현해줘") → 외부 저장소 `mai-sandbox-2`의 worktree에서 워커 실행 → `worker_done` → MAI 대기열에서 `mai finish` 완료, PR·병합 증거는 `mai artifact`로 기록함. 약 41초 걸림 |
| E 장애 복구 | 실제 | 통과 | 실행 중 워커를 `worker-stop`으로 중단 → `mai tick --reconcile`이 감지해 백오프 재시도 → 두 번째 시도는 대체 런타임(Codex)으로 완료함. 중단된 첫 시도의 worktree는 `delegate cleanup` 대상이 아니어서 수동으로 정리함 |
| F 세션 재개 | 실제 | 통과 | 별도 Orca Claude 메인 세션 X가 업무를 접수·`claim`한 뒤 종료됨(터미널 해제). 맥락이 없는 새 세션 Y가 `mai status`·`mai show`로 실행 중 업무와 이벤트 3개를 확인하고, `tick --reconcile`(변화 없음) 뒤 `mai complete`로 이어받아 완료함 |
| G 자동 개발·병합 | 실제 | 통과 | 워커 로컬 커밋 → Coordinator 검증 → push → PR → CI 통과 → squash merge. 테스트 저장소 PR 6건 |
| H 개인 설정 보호 | 실제 | 통과(이력 예외 1건) | 개인 금지어 59개로 작업 트리를 검사해 PASS. 병합한 MAI 커밋 diff, PR #41~#43 본문, 테스트 저장소 커밋·PR도 같은 금지어와 토큰·키 패턴으로 검사함. 커밋 작성자는 noreply 주소뿐임. #41 커밋 이력에 영문 이름 1건이 남았지만 #42에서 현재 파일에서는 지움(이력 재작성은 금지라 그대로 둠) |
| I 리소스 제어 | 실제 | 통과 | 업무 3건 중 2건 실행, 1건은 "동시 워커 한도"로 대기열에 남았다가 다음 tick에서 시작됨 |
| J 일일 보고 | 실제 | 통과 | `mai report --save`에 완료 7, 실패 1, 진행 2, 승인 대기 1이 모두 나옴. PR·병합 증거는 `mai artifact`로 기록함 |
| launchd에서 워커 시작 | 실제 | 불가 확인 | 환경 변수가 없는 셸에서 `worker-start`가 `no_active_sender_terminal`로 거부됨. 무인 운영 구성을 바꾼 근거임 |

확인하지 않은 것:

- 클램쉘 + 외부 모니터 끔 상태에서 시스템이 깨어 있는지
- Orca automation의 실제 주기 실행
- 사용량 한도에 걸렸을 때 Orca가 돌려주는 오류 코드
