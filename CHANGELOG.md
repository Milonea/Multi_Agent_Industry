# 변경 기록

## 미출시

- 단일 메인 세션 운영 계층 `python -m agent_runtime mai`를 추가했습니다. SQLite 기반 업무 대기열(10개 상태, 우선순위, 의존성, 재시도·백오프, 체크포인트, 중복 접수 방지), 결정적 자연어 디스패처(이름·별칭·스킬·프로젝트 별칭, 구현→교차 검증 분해), 동시 워커·에이전트·프로젝트 한도를 지키는 스케줄러, 고위험 범주 승인 대기열, user·org·agent·project·task 계층형 기억, 현황·일일 보고를 제공합니다. 워커 실행은 기존 `delegate start/status/finish`를 그대로 사용합니다.
- 에이전트·프로젝트 운영 설정을 저장소 밖 `ops-config.json`으로 분리하고 합성 예제(`.agents/ops-config.example.json`)를 추가했습니다.
- Claude Code 메인 세션 명령(`.claude/commands/mai.md`), `scripts/mai`, launchd 템플릿, 커밋 전 개인 데이터 검사(`scripts/check_private_leaks.py`)와 한국어 사용 안내(`docs/operations.md`)를 추가했습니다.
- 실제 Orca 1.4.284 워커로 인수 시나리오를 실행했습니다. 결과와 Orca 기능 확인표는 `docs/operations.md`의 "검증 범위"와 `docs/orca-capabilities.md`에 있습니다.
- Orca는 Orca 터미널 밖(launchd 등)에서 시작한 워커를 `no_active_sender_terminal`로 거부합니다. 이 거부는 `차단됨`으로 분류하고 시도 횟수를 쓰지 않습니다. 무인 운영은 Orca automation과 잠자기 방지 LaunchAgent(`caffeinate -s`) 구성으로 바꿨습니다.
- `mai tick`과 `mai run`은 실행 중 워커를 주기적으로 조회하지 않습니다(Orca 폴링 금지 원칙). 결과는 `worker_done` → `mai finish`로 받고, 세션을 다시 열 때만 `mai tick --reconcile`로 한 번 조회합니다.
- 학생의 `persona_profile`이 워커 지시문과 워커 Hook에 함께 적용됩니다. Hook은 표현만 바꾸는 `persona:<profile_id>` 토큰을 읽으며, 이 토큰의 경고는 라우팅을 낮추지 않습니다.
- 교차 검증처럼 앞 업무에 의존하는 업무는 앞 업무 워커의 브랜치에서 시작합니다(`delegate start --base-branch`).
- `mai artifact <id> --artifact kind=ref`로 워커가 끝난 뒤의 PR·병합 증거를 기록합니다. 일일 보고의 "커밋 및 PR"에 나타납니다.
- 개인 운영 디렉터리의 하위 디렉터리(700)와 파일(600) 권한을 모든 단계에 적용했습니다.
- 여러 단어로 된 기술 이름(예: "기능 구현")이 활용형 문장에도 일치합니다.
- Python 3.10에서 문법 오류가 나던 f-string을 고쳤습니다. 최소 지원 버전 CI Job(`validate-py310`)을 추가하고, 3.10 미만에서는 명확한 안내와 함께 종료합니다.
- 공개 예시의 개인 이름을 제거하고, 유출 검사가 영문 금지어를 단어 경계로 비교하게 했습니다.

## 0.6.1 — 2026-11-30

- delegation request·result 계약의 `agent_id`·`route_id` 형식을 Registry 식별자 규칙(`^[a-z][a-z0-9._-]{1,63}$`)과 맞췄습니다. 이전에는 밑줄을 허용하지 않아 `documentation_specialist`, `release_manager` 같은 등록 Agent로 `dispatch-plan`·`delegate start`를 만들 수 없었습니다.
- GitHub 비공개 취약점 보고 기능을 켜고, `SECURITY.md`와 Issue 템플릿의 보안 보고 안내를 비공개 보고 양식으로 바꿨습니다.

## 0.6.0 — 2026-11-30

- 거부된 delegate 보고서를 새 `--report`로 다시 마무리할 수 있습니다. 마무리 기록을 총 5회까지 별도 파일에 보존하고 status와 cleanup은 최신 기록을 사용하며, 실행 Agent·settled 확인과 자동 정리를 매번 적용합니다.
- 위임 spec에 식별자와 `scope`를 예제 그대로 복사하고 실제 수행 범위는 보고 내용에 설명하는 규칙을 추가했습니다.

## 0.5.0 — 2026-11-30

- `delegate start --execute`가 Orca가 처음 만든 Worktree의 브랜치와 공통 Git 디렉터리를 개인 실행 기록에만 보관하고, 정리 뒤 그 원래 브랜치가 다른 Worktree에 체크아웃되지 않았으며 끝 Commit이 원격에 포함된 경우에만 `git branch -d`로 안전 삭제하도록 보완했습니다. `main`·`master`와 원격 HEAD가 가리키는 저장소 기본 브랜치는 삭제 대상에서 제외하며, 원격에 없는 Commit, 사용 중인 브랜치, 확인할 수 없는 상태도 이유와 함께 남기고 경로와 브랜치 이름은 출력하지 않습니다.
- `dispatch-plan` spec 첫 줄을 `Route: project:<id> @agent:<id>`로 바꿨습니다. 이전 형식(`Project: project:...`, `Agent: @agent:...`)은 `Project:` 레이블이 빈 프로젝트 토큰으로 읽혀 Worker Hook에서 라우팅 경고가 났고, implementer 같은 구현 가능 Agent는 읽기 전용 coordinator로 낮아져 계획된 담당자와 페르소나가 적용되지 않았습니다. 구현 가능 Agent의 헤더가 경고 없이 라우팅되는지 확인하는 테스트를 추가했습니다.
- `dispatch-plan`이 만드는 Orca Worker spec에 완료 보고의 제목 또는 본문 첫머리에서 담당 페르소나의 대화 이름과 말투를 사용하고, 페르소나 정보가 없으면 등록된 Agent ID를 사용하도록 안내를 추가했습니다. 이는 보고서 JSON의 식별자 필드나 상태를 바꾸지 않는 표현 규칙입니다.

## 0.4.0 — 2026-11-29

- 페르소나 Context에 응답 언어 지시를 추가했습니다. 선택된 프로파일의 `locale`(예: `ko-KR`)에 따라 진행 보고, 질문, 최종 보고, 위임된 Worker 보고를 그 언어로 쓰고, 코드·명령·식별자·경로·인용한 도구 출력은 원문으로 둡니다. 사용자가 다른 언어를 명시적으로 요청하면 그 요청을 따릅니다. 스타일 없이 locale만 있는 프로파일에도 적용됩니다. 표현 규칙이며 권한이나 라우팅은 바꾸지 않습니다.
- Claude Code용 사용자 범위 Hook 설치 명령 `python -m agent_runtime install-claude-hook`(`--check`, `--claude-config-dir`)을 추가했습니다. Codex와 같은 Wrapper를 `--host claude`로 실행해 Claude Code에도 같은 라우팅·페르소나·응답 언어 Context를 적용하고, MAI 체크아웃 안에서도 위임합니다. 사용자 `settings.json`의 다른 설정과 Hook은 그대로 두고 문서화된 필드(`timeout: 20`, `onFailure: "block"`)만 추가하며 변경 전 백업을 남깁니다. 쓰기 직전에 파일을 다시 읽어 다른 도구의 변경 위에 추가하고 쓰는 도중 바뀌면 거부하며, 심볼릭 링크는 유지하고 대상에 씁니다. 등록 여부는 명령 인자와 필수 필드를 정확히 비교하고 예전 형식 항목은 그 자리에서 갱신하며, Wrapper는 정해진 인자 외에는 차단합니다.

## 0.3.0 — 2026-11-29

- Orca 위임 자동화 4단계로 `delegate status`를 추가했습니다. 개인 실행 기록을 최신 순으로 보여 주고, 각 Task의 상태(`running`, `awaiting_finish`, `done`, `cleanup_incomplete`, `not_accepted`, `start_failed`, `start_unknown` 등), 사람이 확인해야 하는지, 다음 명령을 출력합니다. 끝나지 않은 Task에만 Orca를 읽기 전용으로 조회하고, `--offline`이면 조회하지 않습니다. README와 빠른 시작에 두 명령 위임 흐름을 추가하고 `dispatch-plan`·`ingest-orca-result`를 저수준 명령으로 정리했습니다.
- Orca 위임 자동화 3단계로 정리를 추가했습니다. `delegate finish`는 기본값 `--cleanup auto`로, 결과가 수락된 경우에만 Worker를 release하고 이 Worker를 위해 새로 만든 깨끗한 Worktree를 브랜치와 함께 지웁니다. 지우기 전에 읽기 전용 git 검사로 변경, 원격에 없는 Commit, MAI 체크아웃·현재 디렉터리와의 겹침을 확인하고, 하나라도 불확실하면 남깁니다. `--cleanup keep`으로 끌 수 있고, 끝나지 않은 정리는 `delegate cleanup --task-id`로 다시 시도합니다.
- Orca 위임 자동화 2단계로 `delegate start`를 추가했습니다. 기본은 계획과 실행할 argv만 보여 주고, `--execute`가 있을 때만 계획을 개인 실행 기록(`runs/<task_id>/`, 0700/0600)에 저장하고 Worker를 시작합니다. 시작 실패와 결과 불명은 기록만 하고 자동으로 재시도하지 않습니다. `delegate finish --task-id`로 실행 기록에서 요청과 Dispatch를 찾아 마무리하고 `finish.json`을 남깁니다.
- Orca 위임 자동화 1단계로 `python -m agent_runtime delegate finish`를 추가했습니다. 로컬 Orca의 Dispatch 기록(`worker-show`)으로 receipt를 만들어 수집하므로 손으로 쓰는 receipt와 `runtime_executed` 수동 입력이 필요 없습니다. Orca가 실제로 실행한 Agent가 요청과 다르면 수락하지 않고, 끝나지 않은 Dispatch는 거부하며, 알 수 없는 결과는 `blocked`로 처리합니다. Orca는 절대 경로의 실행 파일과 허용 목록의 읽기 전용 하위 명령으로만 실행합니다. 설계 문서 `docs/design/orca-delegation-automation.md`를 추가했습니다.
- GitHub Actions용 Dependabot 설정(`.github/dependabot.yml`)을 추가했습니다. SHA로 고정한 Action의 갱신 PR을 매주 월요일에 한 묶음으로 제안합니다.
- README에 CI·Release·License 배지, 지원 플랫폼, `--version`, `install-codex-hook`, `dispatch-plan --runtime-agent`, 릴리스·보안 보고 링크를 추가했습니다.

## 0.2.0 — 2026-11-29

- 버전 상수 `agent_runtime.__version__`과 `python -m agent_runtime --version`을 추가했습니다. `scripts/validate_repo.py`가 이 값이 CHANGELOG 최신 릴리스 섹션과 같은지 검사합니다. 버전 태그(`vX.Y.Z`)를 푸시하면 `.github/workflows/release.yml`이 태그와 버전·CHANGELOG 일치, main 포함 여부, 전체 검증을 확인한 뒤 CHANGELOG 섹션(`scripts/release_notes.py`)으로 GitHub Release를 만듭니다. 이미 있는 Release는 바꾸지 않습니다.
- CONTRIBUTING.md에 개발 환경, 데이터 경계, 릴리스 절차를 추가했습니다. Issue 템플릿(버그 보고, 기능 제안, 보안 보고 안내), Pull Request 확인 목록을 추가하고, SECURITY.md의 지원 버전 안내를 갱신했습니다. 릴리스 조건에서 실제 Host·Windows 미검증 항목은 소유자 승인과 미검증 표시가 있으면 허용하도록 정리했습니다.
- CI에 `validate-windows` Job을 추가했습니다. 이 Job이 찾은 Windows 문제를 고쳤습니다. 계약 Schema 읽기, Codex Hook 출력과 CLI·검사 스크립트 출력이 운영체제 기본 인코딩(cp1252) 대신 UTF-8을 사용합니다. 테스트와 오버레이 예제 검증은 Windows의 드라이브 포함 절대 경로를 사용합니다. POSIX 권한 검사와 `install-codex-hook` 테스트는 Windows에서 건너뛰고, 대신 Windows 거부 동작을 테스트합니다.
- 사용자 범위 Codex Route Hook Wrapper(`adapters/codex/global_route_hook.py`)와 설치 명령 `python -m agent_runtime install-codex-hook`(`--check`, `--codex-home`)을 추가했습니다. Wrapper를 저장소 밖 개인 설정 디렉터리에 0600으로 복사하고, 사용자 `hooks.json`에는 기존 그룹 뒤에 UserPromptSubmit 그룹 하나만 추가해 기존 Hook의 신뢰 기록을 보존합니다. 변경 전 백업을 남기고, 이미 등록돼 있으면 Wrapper만 갱신하며, Codex 신뢰 상태는 편집하지 않습니다. macOS·Linux만 지원합니다.
- `dispatch-plan`에 `--runtime-agent`(`codex`·`claude`) 옵션을 추가했습니다. 프로젝트 overlay의 `runtime.agent` 기본값 대신 실제로 시작할 Worker 종류를 지정하며, 요청 계약·spec 보고서 예제·제안 argv가 같은 값을 사용해 다른 Agent로 Worker를 시작해도 결과 수집이 식별자 불일치로 거부되지 않습니다. 지원하지 않는 값과 빈 값은 거부합니다.

## 0.1.0 — 2026-11-29

첫 공개 릴리스입니다. MIT 라이선스로 배포합니다.

- MIT 라이선스(`LICENSE`)를 적용하고 README와 공개 이전 보고서의 라이선스 안내를 갱신했습니다.
- Codex CLI 0.172.0에서 폐기 예정인 `multi_agent` 기능 플래그를 안정화된 `multi_agent_v2`로 교체했습니다. 기존 custom Agent 등록과 동시 실행 제한은 유지하면서 시작 시 중복으로 표시되던 폐기 경고를 제거합니다.
- Codex UserPromptSubmit Hook이 형식이 잘못됐거나 해석할 수 없는 라우팅 토큰(자리표시자 값, 미등록·비활성 Agent, 미등록·`inventory_only` Project, 해석 불가능·모호한 Role, 같은 종류의 상충 값, 잘못된 지원 Agent)을 차단하지 않고 무시한 뒤 `additionalContext`에 고정 문구의 `Routing warning`을 추가합니다. hold Project의 구현 가능 Agent 도달, 잘못되거나 안전하지 않은 Registry·오버레이·페르소나·라우트 상태, 작업 디렉터리 identity·모호성 오류, 잘못된 Hook 입력은 계속 차단합니다. hold 대상에서는 상충·모호로 무시될 그룹 안의 유효 값이라도 구현 가능 Agent를 가리키면 차단합니다. 프롬프트를 단일 비중첩 Lexer로 토큰화해 한 토큰 값 안의 글자가 다른 토큰으로 해석되지 않으며, ASCII가 아닌 값은 대소문자 변환 전에 거부합니다. 비활성·불완전 Binding의 구현 가능 Agent도 hold 대상에서는 차단하고, 종류별 선택 후보는 처음 64개의 서로 다른 값으로 제한합니다. ASCII 대문자 토큰은 이전처럼 소문자로 정규화합니다. 어떤 토큰이든 무시·제거되면 구현 가능 Agent로 라우팅하지 않고 coordinator로 낮추는 degraded mode를 추가했습니다(그 턴은 라우트 상태를 저장하지 않음). 종류 단어는 ASCII 대소문자 무시로 비교하고, zero-width 등 Unicode 서식·제어·구분 문자와 따옴표·backtick을 구분자로 취급하며, 빈 값 접두사도 경고합니다. 앞 글자에 붙은 접두사는 경고 없이 건너뛰고 같은 조각의 다음 경계 토큰을 계속 읽습니다. 64개 상한은 해석 가능한 후보에만 적용합니다. `dispatch-plan`은 프롬프트 토큰을 파싱하지 않아 변경이 없습니다. 복구는 변경 Commit revert로 수행합니다.
- Orca를 실행하지 않는 dispatch-plan과 delegation-result 수집 CLI를 추가했습니다. 합성 검증만 수행했으며 실제 Host는 미검증입니다. 복구는 변경 Commit revert로 수행합니다.

- 저장소 밖 개인 프로젝트 오버레이(`project-overlay.json`, `MULTI_AGENT_INDUSTRY_PROJECT_OVERLAY`)를 추가했습니다. 실제 프로젝트 경로·저장소·상태·프로젝트별 페르소나 배정은 개인 파일에만 두고, 공개 저장소에는 Schema, 로더, 합성 예제와 테스트만 둡니다. 유효 라우트는 Registry와 오버레이의 합집합이며 ID·경로 충돌은 차단합니다.
- Project 상태 `active`·`hold`·`inventory_only`를 추가했습니다. `hold`에서는 `hold_agent_id`로 라우팅하고 구현 가능 Agent를 명시 토큰·Role·기존 상태로도 거부하며, `inventory_only`는 라우팅하지 않습니다.
- 페르소나 우선순위 맨 위에 프로젝트 Agent·Role 배정 계층을 추가했습니다. 라우트의 활성 Project가 오버레이에 있을 때만 적용합니다.
- Codex Hook Context에 `project_status`와 오버레이 `constraints`를 추가했습니다. 경로·저장소·Runtime 식별자는 전달하지 않습니다.
- Project 경로 매칭과 충돌 검사를 파일 시스템 기준(inode, 없는 경로는 정규화 철자)으로 바꿨습니다. 대소문자·Unicode 정규화·별칭 철자로 `hold`를 우회할 수 없습니다.
- 개인 설정 파일을 `O_NOFOLLOW`·디렉터리 descriptor·`fstat`으로 읽어 확인과 읽기 사이의 경로 교체를 막았습니다. 파일의 직접 상위 디렉터리가 심볼릭 링크이면 거부합니다.
- 개인 파일 읽기·생성을 저장소 밖 검사를 통과한 실제 경로에 고정했습니다. 해석한 경로를 구성 요소 단위 `O_NOFOLLOW`로 열고 검사 시점 identity와 비교하므로, 상위 심볼릭 링크를 검사 뒤에 바꿔도 저장소 안 파일을 읽거나 쓰지 않습니다.
- 개인 파일의 저장소 밖 검사를 문자열 비교에서 상위 디렉터리 identity 비교로 바꿨습니다. 대소문자·Unicode 정규화 철자를 바꿔 저장소 안 파일을 개인 설정으로 읽거나 만들 수 없습니다. `scripts/validate_repo.py`의 경계 검사도 같은 함수(`is_within`)를 씁니다.
- 경로 identity 확인에서 ENOENT/ENOTDIR 이외의 stat 오류(순환 링크, 권한 거부 등)는 철자 비교로 넘어가지 않고 차단합니다.
- CI에 macOS 추가 Job(`validate-macos`)을 두어 대소문자·Unicode 정규화 관련 테스트도 실행합니다. 필수 통합 검사는 기존 `validate`입니다.
- 오버레이와 Registry 라우트의 오류 메시지에서 Project ID, 키와 값을 제거했습니다.
- `init-project-overlay`, `validate-project-overlay` CLI 명령을 추가했습니다. 개인 설정 파일 안전 검사를 공통 모듈(`agent_runtime/private_files.py`)로 옮겼습니다.
- `.agents/project-routes.example.json`과 그 Schema(`.agents/schemas/project.schema.json`)를 `.agents/project-overlay.personal.example.json`과 `.agents/schemas/project-overlay.schema.json`으로 대체했습니다. `scripts/validate_repo.py`가 예제의 합성 식별자와 자리표시자 경로를 검사합니다.
- Project 라우트에 선택 필드 `path`를 추가했습니다. Codex 이벤트의 작업 디렉터리가 선언된 경로 안에 있으면 해당 Project를 선택하며, 명시 `project:` 토큰과 같은 범위의 기존 상태가 우선합니다. 기존 문자열 형식 라우트는 그대로 유효하고 기본 `project_routes`는 비어 있습니다.
- Codex Hook의 라우트 상태 범위를 세션 ID와 작업 디렉터리의 불투명 Hash로 바꿨습니다. 같은 세션에서 다른 디렉터리로 이동하면 이전 담당자를 이어받지 않습니다. 상대 경로 `cwd`는 차단합니다. 이전 형식의 상태 파일은 더 이상 읽지 않으며 삭제해도 됩니다.
- 라우팅 우선순위의 마지막 단계(Registry 기본 Agent Fallback)를 문서와 테스트로 명시했습니다.
- Conversation Handoff 계약에 표현 전용 선택 필드 `supporting_presentation_profile_ids`를 추가하고 기존 `active_presentation_profile_id`에 표현 전용 설명을 붙였습니다.
- Portfolio Baseline에 `retired` Role을 추가하고, 매니페스트의 `external` availability를 보고서 Schema 값(`outside_registered_scope`)으로 변환하며, `.tmp*` 제외 규칙을 측정 정책에 명시했습니다. 합성 Fixture 기반 테스트를 추가했습니다.
- Coordinator와 Agent 설정 문서에 소유권이 겹치지 않는 작업만 병렬 배정하는 규칙을 추가했습니다.
- 공유·개인 페르소나 설정에 표현 전용 `presentation_policy`(규칙, 맥락별 존재감, 대화 예산)를 추가했습니다. 보안·파괴적 작업 맥락의 존재감은 낮게 제한하며 Codex Hook은 병합된 규칙을 Context로만 전달합니다.
- 공유 기본값에는 캐릭터 중립적인 일반 표현 규칙만 두었습니다. 기존 운영 저장소의 개인 페르소나 규칙은 사용자 전용 설정 파일로만 옮겼습니다.
- 저장소 공유 페르소나 기본값과 사용자별 비공개 설정을 별도 계층으로 추가했습니다.
- 개인 프로파일 우선순위, 사용자 경로 권한 검사, CLI 초기화·검증 및 Codex Hook Context 적용을 추가했습니다.
- 개인 설정 값이나 개인 프로파일 예시는 저장소에 포함하지 않았습니다.

### 최초 마이그레이션

- 범용 Agent Registry, Role 기반 라우팅, 최소 대화 상태 및 근거 기반 Handoff를 추가했습니다.
- Portfolio Control Plane의 업무 계약, Capability/Validation Registry, 현실 점검, 선택, 재시도, Evidence 및 보류 로직을 추가했습니다.
- Codex CLI 선택형 Hook Adapter와 합성 예제 설정을 추가했습니다.
- 공통 개발 템플릿의 운영 정책과 필수 PR 항목을 보존하고 문서를 한국어로 정리했습니다.
- 실제 개인 정보, 프로젝트 Snapshot 및 외부 서비스 자격 증명은 포함하지 않았습니다.
