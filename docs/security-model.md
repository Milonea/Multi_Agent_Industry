# 보안 모델

## Orca 계획·수집 경계

`dispatch-plan`과 `ingest-orca-result`는 계획/수집 전용이며 프로세스를 실행하지 않습니다. `reportPath`는 어떤 명령도 자동으로 읽지 않습니다. 명시적 opt-in 명령 `delegate`만 로컬 Orca를 실행합니다. `delegate finish`는 읽기 전용 조회(`orchestration worker-show`)만, `delegate start`는 `--execute`가 있을 때만 Worker 시작(`orchestration worker-start`)을 실행하며 실패하거나 결과를 알 수 없는 시작을 자동으로 재시도하지 않습니다. 정리(`delegate finish`의 기본 `--cleanup auto`, `delegate cleanup`)는 수락된 결과에서만 `orchestration worker-release`와 `worktree rm --delete-branch`를 실행합니다. 지우기 전에 읽기 전용 git 명령(`PATH`의 git, 셸 없음, 시간 제한, `GIT_OPTIONAL_LOCKS=0`)으로 새로 만든 Worktree 루트인지, MAI 체크아웃·현재 디렉터리와 겹치지 않는지, 변경과 원격에 없는 Commit이 없는지 확인하고, 하나라도 불확실하면 남깁니다. Worktree가 제거된 뒤 시작 시 개인 기록에 남긴 원래 브랜치가 존재하고 다른 Worktree에서 사용 중이지 않으며 끝 Commit이 원격에 포함된 경우에만 같은 실행 경계에서 `git branch -d`로 삭제하고, 강제 삭제는 사용하지 않습니다. `main`·`master`와 원격 HEAD가 가리키는 저장소 기본 브랜치는 이 조건과 무관하게 삭제하지 않습니다. 실행 기록은 저장소 밖 개인 디렉터리에 덮어쓰지 않는 0600 파일로 남습니다. `delegate status`는 실행 기록을 읽고, 끝나지 않은 Task에만 읽기 전용 `worker-show`를 실행합니다. 실행 파일은 `--orca` 또는 `ORCA_CLI_COMMAND`의 절대 경로만 사용하고 `PATH`에서 찾지 않으며, 셸 없이 고정 허용 목록의 하위 명령만 `--environment local --json`으로 30초 제한 안에서 실행합니다. 출력은 크기 제한과 엄격한 JSON 해석을 거칩니다([설계](design/orca-delegation-automation.md)). spec에는 오버레이 경로, Worktree root와 저장소 메타데이터를 넣지 않으며 표현 Context는 공개 스타일 필드만 사용합니다. 개인 identity/source는 전달하지 않습니다. 자유 텍스트는 Coordinator가 검토해야 하며 일반 개인정보 탐지를 보장하지 않습니다. JSON 입력과 목표 파일은 2MB로 제한하고 오류에 report 본문을 출력하지 않습니다. 출력은 `private_files` 보호를 재사용합니다. 실패와 생존 여부 불명확 escalation은 완료로 승격하지 않습니다.

계획에 포함된 검증 명령과 수동 게이트는 Worker spec 안내일 뿐 Core가 실행하거나 해제하지 않습니다. 결과 수집은 MAI 계약의 식별자·범위·상태를 검사하고, Coordinator가 `runtime_executed`를 명시한 실제 실행과 Dispatch 추적 이외의 작업 근거가 모두 있어야 완료 Handoff를 수락합니다. 보고 예제의 교체 마커가 하나라도 남거나 결과 형식이 대상 저장소의 다른 계약으로 바뀌면 잘못된 보고서로 처리합니다.

## 신뢰 경계

사용자 대화, 로컬 작업 공간, Agent Registry, Runtime Binding, 외부 서비스 및 GitHub 저장소는 별도 신뢰 경계입니다. 공개 Registry에 등록된 역할이나 Persona가 신뢰 경계를 바꾸거나 권한을 추가할 수 없습니다.

## 최소 권한

Registry는 읽기·검토 및 필요한 로컬 Workspace 작업만 선언합니다. Codex Runtime은 Implementer와 Documentation Specialist만 workspace-write를 사용하고 나머지 역할은 read-only로 제한합니다. 외부 쓰기, 배포 및 서비스 운영 권한은 기본적으로 활성화되지 않습니다. Capability Registry도 외부 쓰기 Capability에 명시적인 승인을 요구합니다. 승인만으로 실행되는 Adapter가 생기지는 않습니다.

## 라우팅 상태

Codex Hook은 프롬프트 본문이나 Transcript를 파일로 저장하지 않습니다. 상태 파일에는 버전, 활성 Agent ID, Project ID 및 지원 Agent ID만 포함됩니다. 파일 이름은 세션 ID와 해석된 작업 디렉터리를 함께 SHA-256으로 Hash한 값이며 세션 ID나 경로 자체는 파일 이름과 내용에 남지 않습니다. 같은 세션이라도 작업 디렉터리가 바뀌면 새 범위로 시작하므로 다른 디렉터리의 담당자 연속성이 새지 않습니다. 상대 경로나 누락된 작업 디렉터리는 차단합니다. 상태 파일은 OS 임시 폴더의 전용 하위 경로에 기록합니다. POSIX에서는 디렉터리 0700, 파일 0600 권한을 확인하고 심볼릭 링크를 거부합니다.

작업 종료 후 불필요한 상태 폴더는 삭제할 수 있습니다. 이 상태는 대화의 기록이나 백업이 아닙니다. Windows ACL 권한은 런타임에서 별도 확인하지 않으므로 공유 계정이나 다중 사용자 호스트에서 Hook을 신뢰하기 전에 검증이 필요합니다.

## 페르소나 설정

공유 기본값은 저장소의 `.agents/persona-settings.json`에서 관리합니다. 개인 설정은 OS 사용자 설정 디렉터리에 두며, 경로를 바꿀 때는 `MULTI_AGENT_INDUSTRY_PERSONA_SETTINGS`에 절대 경로를 지정합니다. 런타임은 개인 설정 경로가 저장소 안을 가리키거나 설정 파일이 심볼릭 링크인 경우 거부합니다. POSIX에서는 파일과 상위 개인 설정 디렉터리가 소유자 전용 권한이어야 합니다. Windows ACL은 코드에서 검사하지 않습니다.

공유 전역 프로파일은 `profile_id`, `locale`, `style`, `tone_tags`만 허용합니다. 개인 프로파일은 여기에 상세 인물 데이터와 해시 기반 원본 정보를 더할 수 있습니다. 선택된 인물 데이터만 Codex 추가 Context로 전달하며 원본 경로·해시는 전달하지 않고 라우팅 상태 파일에도 저장하지 않습니다. 페르소나 값으로 권한, 역할, 경로, Capabilities, Runtime Binding 또는 명령을 변경할 수 없습니다. 개인 설정 내용과 실제 사용자 값은 저장소나 CI fixture에 넣지 않습니다. `presentation_policy` 규칙도 표현 전용이며, 보안과 파괴적 작업 맥락의 페르소나 존재감은 `medium_low`를 넘도록 설정할 수 없습니다.

## 개인 프로젝트 오버레이

실제 프로젝트 이름, 경로, 저장소, 프로젝트별 페르소나 배정과 Runtime 식별자는 저장소 밖의 개인 `project-overlay.json`에만 둡니다. 공개 Registry의 `project_routes`는 비어 있고, 공개 예제는 합성 `sample-*` 값과 `/path/to/` 자리표시자만 사용하며 `scripts/validate_repo.py`가 이를 검사합니다. 파일은 개인 페르소나 설정과 같은 규칙(저장소 밖, 심볼릭 링크 금지, POSIX 0600/0700, 현재 사용자 소유)을 따르고, 검증 실패 시 내용을 출력하지 않고 차단합니다.

오버레이는 등록된 Agent를 선택하고 작업을 좁힐 수만 있습니다. 권한·실행 키는 위치와 관계없이 거부하고, `constraints`는 제한 문장으로만 전달합니다. `hold` Project에서는 구현 가능 Agent를 명시 토큰이나 기존 상태로도 선택할 수 없습니다. Hook Context에는 Project ID, 상태와 constraints만 들어가며 `path`, `worktree_roots`, `repository`, Orca 식별자와 페르소나 출처는 전달하지 않습니다. 라우트 상태 파일은 계속 ID만 저장합니다. `validation`, `manual_gates`와 `runtime`은 `dispatch-plan`의 검토용 계획에만 사용되며 명령 실행이나 권한 부여를 일으키지 않습니다.

경로 동일성은 파일 시스템 기준으로 판단합니다. 두 경로가 모두 존재하면 장치·inode(`st_dev`, `st_ino`)로 비교하므로, 대소문자를 구분하지 않거나 Unicode 정규화(NFC/NFD)를 구분하지 않는 파일 시스템의 다른 철자나 심볼릭 링크 별칭으로 `hold` Project를 벗어날 수 없습니다. 경로가 없을 때(ENOENT/ENOTDIR)만 정규화 철자(`normcase`, NFC, macOS·Windows에서는 casefold)로 비교합니다. 심볼릭 링크 순환, 권한 거부, I/O 오류 같은 다른 stat 오류는 철자 비교로 넘어가지 않고 매칭 실패로 처리해 Hook을 차단합니다. 충돌 검사는 inode와 정규화 철자 중 하나라도 같으면 차단합니다. 작업 디렉터리 해석이나 매칭 중 오류가 나면 Project 없음으로 넘어가지 않고 Hook 전체를 차단합니다.

개인 파일(페르소나 설정과 프로젝트 오버레이)은 경로를 한 번 해석한 실제 경로로 저장소 밖 검사를 하고(경로 문자열이 아니라 상위 디렉터리 identity로 판단하므로 대소문자·Unicode 정규화가 다른 저장소 경로 철자도 저장소로 인식), 검사 시점의 상위 디렉터리와 파일 identity(`st_dev`, `st_ino`)를 기록합니다. POSIX에서는 그 실제 경로를 `/`부터 구성 요소 단위로 `O_DIRECTORY|O_NOFOLLOW`로 따라가 열고, 연 디렉터리의 identity가 검사 시점과 다르면 차단합니다. 따라서 상위 별칭 심볼릭 링크가 검사 뒤에 다른 곳(예: 저장소)을 가리키도록 바뀌어도 읽기·생성 위치가 바뀌지 않습니다. 파일은 그 디렉터리 descriptor 기준으로 `O_NOFOLLOW|O_CLOEXEC`로 열고, identity가 검사 시점의 파일과 다르면 차단합니다. 종류, 소유자(euid), 권한(0077 비트 없음)은 열린 descriptor의 `fstat`으로 확인하고 내용도 같은 descriptor에서 읽습니다. 확인 뒤 경로가 바뀌어도 바뀐 파일을 읽지 않습니다. 파일 자체와 그 직접 상위 디렉터리가 심볼릭 링크이면 거부합니다. 그보다 위의 경로 구성 요소(예: macOS의 `/var` → `/private/var`)는 심볼릭 링크여도 허용하지만, 최종 디렉터리와 파일의 소유자·권한 검사는 그대로 적용합니다. 저장소 밖 검사는 완전히 해석한 실제 경로로 합니다. 파일이 없으면 디렉터리 권한과 관계없이 빈 설정으로 처리합니다. Windows에는 descriptor 검사와 ACL 검사가 없습니다.

오버레이·Registry 라우트의 검증 오류 메시지에는 Project ID, 알 수 없는 키, 경로 같은 값을 넣지 않고 위치 번호(`project entry #N`)만 표시합니다. CLI와 Hook도 이 일반 메시지만 출력합니다.

## 입력과 결과

Registry와 상태 파일은 엄격한 필드 검증을 거칩니다. Project 라우트의 선택 `path`는 라우팅 선택에만 쓰이며 권한이나 파일 접근 범위를 넓히지 않습니다. 프롬프트의 자유 텍스트 이름·별칭으로 라우트를 추정하지 않으므로 대화 내용만으로 담당자가 바뀌지 않습니다. Conversation Handoff 계약의 `active_presentation_profile_id`와 `supporting_presentation_profile_ids`는 표현 전용 선택 필드이며 권한이나 라우팅을 결정하지 않습니다.

| 처리 | 입력 또는 상태 | 보안 효과 |
| --- | --- | --- |
| 경고 후 무시 | 형식이 잘못되거나 ASCII가 아닌 Agent·Role·Project 선택 토큰 | 해당 토큰이 없는 프롬프트와 같은 라우트를 사용 |
| 경고 후 종류 전체 무시 | 잘못됐거나 해석 불가능한 항목을 제외한 뒤 같은 선택 종류에 서로 다른 값이 둘 이상 남음 (hold 대상에서 그중 구현 가능 Agent가 없을 때) | 충돌한 선택 종류가 라우트 권한을 바꾸지 못함 |
| 경고 후 무시 | 미등록·비활성·불완전 Agent, 미등록·`inventory_only` Project, 해석 불가능·모호한 Role | 해당 선택 토큰이 없는 프롬프트와 같은 라우트를 사용 |
| 경고 후 항목 제거 | 잘못됐거나 사용할 수 없거나 중복이거나 활성 Agent와 같은 지원 Agent | 다른 유효 지원 항목과 활성 라우트는 유지 |
| 차단 | hold Project에서 구현 가능 Agent를 선택하는 명시 Agent·Role·지원 Agent·연속성·작업 디렉터리 라우트 | 구현 권한 도달 방지 |
| 차단 | 상충·모호로 무시될 그룹을 포함해 프롬프트가 이름 붙인 유효·해석 가능 Agent·Role 값 중 하나라도 hold 대상(후보 Project 포함)에서 구현 가능 Agent를 가리킴 | 무시 경로로 hold 차단을 우회하지 못함 |
| 차단 | 잘못되거나 안전하지 않은 Registry·프로젝트 오버레이·페르소나·라우트 상태 | 손상된 신뢰 근거 사용 방지 |
| 차단 | 작업 디렉터리 identity 오류·모호한 Project 매칭·잘못된 Hook 입력 | Project hold와 상태 범위 우회 방지 |

토큰 경고는 선택을 넓히지 않습니다. 구조적 불변식(degraded mode): 어떤 라우팅 토큰이든 무시·제거되면 최종 활성·지원 Agent에 구현 가능 Agent가 없어야 하며, 해석 결과가 그렇지 않으면 coordinator(읽기 전용)로 낮추고 고정 경고를 붙입니다. 이 턴은 라우트 상태를 저장하지 않습니다. hold 차단이 우선합니다. 이 불변식 덕분에 Lexer나 정규화의 새 우회가 생겨도 경고가 나는 한 쓰기 권한 라우트에 도달하지 않습니다. 앞 글자에 붙은 토큰 접두사는 선택이 되지 않으므로 경고 없이 건너뛰되, 조각 전체를 버리지 않고 같은 조각의 다음 경계 토큰을 계속 읽으므로 붙은 접두사로 뒤의 선택이나 hold 차단을 숨길 수 없습니다. 경고·degraded mode·hold 검사는 경계에 있는 명시적 토큰 문법에만 적용되어 일반 산문, 코드, Markdown, URL, 이메일이 오경고하거나 오차단하지 않습니다. 종류 단어는 ASCII 대소문자만 무시해 비교하고, Unicode C·Z 범주 문자(zero-width 등)와 따옴표·backtick은 구분자로 취급합니다. 잘못된 토큰을 제외한 결과는 그 토큰을 처음부터 쓰지 않은 프롬프트와 같은 라우트이며, 잘못된 토큰 옆의 유효한 구현 가능 Agent 토큰은 제거하지 않으므로 hold 차단이 계속 적용됩니다. 유효한 지원 Agent도 hold 검사 전에 제거하지 않습니다. 프롬프트는 단일 비중첩 Lexer로 한 번만 토큰화하므로 무시된 토큰 값 안에 다른 종류의 토큰 글자를 넣어 선택을 추가할 수 없습니다. ASCII가 아닌 값은 대소문자 변환 전에 거부하므로 유니코드 유사 문자가 등록 Agent로 접히지 않습니다. 등록됐지만 Binding이 비활성·불완전한 구현 가능 Agent도 가용성 필터 전에 hold 검사에 넣으므로 hold 대상에서는 차단됩니다. 종류별 선택 후보는 처음 64개의 서로 다른 값으로 제한하지만 hold 검사는 등록된 모든 값에 대해 선형 시간으로 수행합니다. 같은 종류의 상충 값이나 여러 Agent에 매핑된 Role처럼 무시될 선택도 Hook이 먼저 `hold_refuses_any`로 모든 후보 Project·Agent 조합을 검사하므로, 그중 하나라도 hold 대상의 구현 가능 Agent이면 차단합니다. 무시와 경고는 형식이 잘못됐거나 해석할 수 없는 값에만 적용됩니다. 연속성과 작업 디렉터리 Project 선택은 기존 라우터의 hold 검사를 그대로 거칩니다.

경고 문장은 `additionalContext`에 고정 문구로만 추가하고 프롬프트 본문, 토큰 값, 경로, 저장소 이름과 개인 식별자를 넣지 않습니다. 상태 파일에는 계속 버전과 Agent·Project ID만 저장하며 경고나 프롬프트는 저장하지 않습니다. Registry 파일 자체의 미등록 참조나 불완전한 구조, 권한 초과 요청 및 불완전한 Handoff 결과는 계속 차단됩니다. Evidence Report는 알려진 Credential 패턴 및 민감 필드 이름을 마스킹하지만 일반 데이터 유출을 완벽히 탐지한다고 보장하지 않습니다. 공개 전에 파일을 별도로 검토해야 합니다.

## 사용자 범위 Hook 경계

MAI 저장소 밖의 Codex 세션에 라우팅을 적용하는 사용자 범위 Wrapper는 MAI 체크아웃 또는 그 하위에서는 프로젝트 로컬 Hook과 중복되지 않도록 no-op이어야 합니다. MAI 체크아웃이나 Adapter가 없을 때만 아무 출력 없이 성공 종료하는 fail-open을 사용하고, Adapter를 실행한 뒤의 Registry·개인 파일·상태·입력 오류는 기존 fail-closed 동작을 유지합니다. Wrapper가 프롬프트를 기록하거나 MAI를 자동 설치·갱신해서는 안 됩니다.

Codex에서 새 Hook을 신뢰하기 전에 사용자 범위 설정, Wrapper와 위임 대상 Adapter를 검토합니다. 프로젝트 신뢰는 권한 경계의 일부이며 중첩 Git 저장소에는 각각 별도 신뢰가 필요할 수 있습니다. 사용자별 Wrapper 경로와 신뢰 상태는 공개 저장소나 개인 프로젝트 오버레이에 기록하지 않습니다.

## 외부 Integration

현재 공개 Core에는 실제 외부 서비스 Adapter가 포함되어 있지 않습니다. 향후 연동은 별도 모듈로 두고 선택적 의존성, Mock/합성 Fixture, Dry-run, Allowlist, 인증·서명 확인, 멱등성, 재시도 제한, 쓰기 승인 및 복구 전략을 구현해야 합니다.

## 저장소 운영

- 개인 데이터, 실제 로그, 로컬 절대 경로, 비밀정보와 운영 Snapshot을 커밋하지 않습니다.
- 공개 Pull Request에서는 외부 Fork 코드에 쓰기 권한이나 저장소 비밀을 노출하지 않습니다.
- CI는 읽기 전용 권한을 사용하며 외부 Action을 검토된 Commit SHA에 고정합니다.
- 정책·권한·CI 변경은 정책 무결성 검사에 포함합니다.
- 보안 문제를 공개 Issue에 비밀이나 재현용 자격 증명과 함께 올리지 않습니다.
