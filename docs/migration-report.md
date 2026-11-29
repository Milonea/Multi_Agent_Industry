# 공개 마이그레이션 보고서

## 목적

Multi Agent Industry는 프로젝트와 페르소나에 종속된 운영 설정을 포함하지 않고, 범용 멀티에이전트 업무 계약과 검증 가능한 오케스트레이션 Core를 제공하는 공개 프로젝트입니다. 이 보고서는 최초 공개 이전과 후속 PR 4–11에서 추가한 범용 기능, 공개·개인 데이터 경계와 실제 검증 범위를 함께 기록합니다.

## 구현된 구성

- Agent ID, Role, Capabilities, Responsibilities, Permissions, Runtime Binding 및 Escalation Policy를 분리한 Agent Registry
- 명시 Agent·Role·Project, 작업 디렉터리와 같은 세션·디렉터리 범위의 연속성을 지원하는 결정적 라우팅
- 실제 실행과 Evidence가 확인된 경우에만 결과를 수락하는 Handoff 경계
- Task·Result·Lifecycle·Semantic Event 및 Core 데이터 Schema
- Reality Scanner, Capability Registry, State Ledger 계약, Dependency Graph, Work Selection, Validation Policy, Evidence Report 및 bounded retry
- 승인된 외부 작업도 명시적 Adapter가 없으면 실행하지 않는 Cross-domain Planner
- Codex CLI용 선택형 UserPromptSubmit Adapter, 안정화된 `multi_agent_v2` 설정 및 역할별 사용자 정의 Agent 설정
- Orca를 호출하지 않는 Dispatch 계획과 Coordinator가 명시적으로 제공한 receipt·report 수집
- 저장소 밖 개인 프로젝트 오버레이, 공유·개인 페르소나 계층과 표현 전용 `presentation_policy`
- 별도 역할을 둔 한국어 README, 빠른 시작, 아키텍처, 설정, 보안 및 Runtime 문서

## PR 4–11 반영 범위

| 범위 | 공개 프레임워크에 반영한 내용 |
| --- | --- |
| PR 4 | 공유·개인 표현 정책의 규칙, 맥락별 존재감과 대화 예산. 보안·파괴적 맥락의 존재감 상한과 표현 전용 경계 |
| PR 5 | Portfolio Baseline의 `retired` Role·외부 범위 변환·측정 제외 규칙과, 소유권이 겹치지 않는 작업만 병렬 배정하는 원칙 |
| PR 6 | 작업 디렉터리 Project 선택, 가장 깊은 경로 우선, 같은 세션·작업 디렉터리로 제한한 라우트 상태와 명시적 기본 Fallback |
| PR 7 | 실제 프로젝트 정보를 저장소 밖에 두는 개인 오버레이, `active`·`hold`·`inventory_only`, 프로젝트 페르소나 계층과 개인 파일 hardening |
| PR 8–9 | 실행 없는 `dispatch-plan`, 명시적 `ingest-orca-result`, MAI 결과 계약 예제·교체 마커·사전 검사와 근거 기반 수락 |
| PR 10 | 형식·해석 오류의 경고 처리, 안전 오류의 차단 유지, 경고가 난 쓰기 경로를 읽기 전용으로 낮추고 상태를 보존하는 degraded mode |
| PR 11 | 폐기 예정 기능 플래그를 안정화된 `multi_agent_v2`로 교체하고 기존 custom Agent·동시 실행 설정을 유지 |

## 범용화와 데이터 경계

공개 기본 설정에는 개인 프로젝트, 사용자 대화, 운영 Snapshot, 외부 서비스 자격 증명 또는 사용자별 페르소나 원문을 포함하지 않습니다. 공유 Registry의 프로젝트 라우트는 비어 있고 예제는 합성 식별자와 자리표시자 경로만 사용합니다. Persona 확장 인터페이스와 표현 정책은 문구만 조정하며 권한, 라우팅, Runtime Binding 또는 검증 상태를 바꿀 수 없습니다.

실제 프로젝트 이름·경로·저장소·상태·Worktree root·프로젝트별 페르소나 배정·검증·수동 게이트와 Orca 계획 정보는 저장소 밖 개인 프로젝트 오버레이에만 둡니다. 오버레이는 등록된 Agent를 선택하고 작업을 좁힐 수만 있습니다. `hold`는 읽기 전용 보류 담당자로 전환하고 구현 가능 Agent 도달을 차단하며, `inventory_only`는 라우팅하지 않습니다.

개인 페르소나와 프로젝트 오버레이는 저장소 밖의 사용자 설정 경로에 있고 POSIX에서 현재 사용자 소유의 0700 디렉터리와 0600 파일을 요구합니다. 파일과 직접 상위 디렉터리의 심볼릭 링크를 거부하고 descriptor·identity 검사로 확인 뒤 교체를 막습니다. Windows에서는 ACL과 descriptor 경계를 코드가 직접 검증하지 않습니다.

외부 서비스 Integration은 현재 활성화되어 있지 않습니다. 외부 서비스 쓰기, 배포, 개인 프로파일 관리자 및 장기 데이터베이스는 지원 기능으로 제공하지 않습니다.

## 페르소나 이전

기존 운영 설정의 사용자별 페르소나는 공개 저장소에 넣지 않고 사용자 전용 개인 설정 파일로 옮겼습니다. 공개 저장소에는 Schema, 로더, 검증 코드와 빈 예제만 있습니다.

| 항목 | 개인 설정 위치 | 상태 |
| --- | --- | --- |
| 인물 정체성·말투·반응·관계 | `profiles` | 완료. 원본 해시 검증은 개인 환경에서 수행 |
| 기본 Agent의 페르소나 배정 | `assignments.agents` | 완료 |
| 호칭·이름 사용·관계 우선순위·보고 소유·안전 시 존재감 축소 규칙 | `presentation_policy` | 완료 |
| 맥락별 존재감과 대화 예산 | 공유 기본값과 개인 `presentation_policy` | 완료 |
| 프로젝트별 Agent·Role 배정 | 개인 프로젝트 오버레이의 `persona_assignments` | 지원 |
| 캐릭터 중립적인 일반 표현 규칙 | 공유 `.agents/persona-settings.json` | 완료 |

프로젝트 전용 업무 Role, 외부 서비스 Integration, 프로젝트 상태와 운영 기록은 범용 Core 범위가 아니므로 공개 저장소로 이전하지 않았습니다. 일반 Role의 책임과 권한은 Agent Registry로 대체했습니다.

## 개발 템플릿

저장소의 기존 개발 정책, 기본 브랜치 보호 원칙, 단일 통합 검증, 진짜 수동 게이트, 필수 Pull Request 항목과 리뷰 흐름을 보존했습니다. 기존 템플릿의 문서는 정책 의미를 유지하도록 한국어로 정리했습니다. 프레임워크의 업무 계약과 저장소 자체의 개발 운영 정책은 별도 문서에서 관리합니다.

## 설치 및 검증

Core는 Python 3.10 이상과 표준 라이브러리만 사용합니다. GitHub Actions는 Linux의 Python 3.12에서 필수 `validate` Job을 실행하고 macOS Job도 같은 명령을 실행합니다. 기본 검증 명령은 다음과 같습니다.

    python3 -m agent_runtime validate
    python3 -m unittest discover -s tests
    python3 scripts/validate_repo.py
    git diff --check

2026-11-29 기준 확인 범위입니다. “실제 Host”는 Codex 프로세스가 Hook을 호출한 검사를 뜻하고, 단위 테스트나 stdin 재생은 “합성”으로 구분합니다.

| 검사 | 결과 | 검증 경계 |
| --- | --- | --- |
| Python 단위·계약 테스트 | 통과, 198개 | macOS, Python 3.14.0 로컬. 합성 Fixture와 subprocess 포함 |
| 문서·정책·Schema·Runtime 권한 검사 | 통과, JSON 23개·TOML 11개·Markdown 링크 32개 | `scripts/validate_repo.py`; 정책 무결성, Runtime 권한과 합성 오버레이 검사 포함 |
| Agent Registry 정합성 | 통과, Agent 10개·동시 실행 4개 | 로컬 Registry 검사 |
| Codex 기능 설정 | 통과 | 실제 Codex CLI 0.172.0에서 `multi_agent_v2` 활성, custom Agent 10개 유지, 폐기 경고 제거 확인 |
| 합성 UserPromptSubmit 검사 | 통과 | 명시·Role·Project·작업 디렉터리·연속성, 오버레이 상태, 경고·차단·degraded mode와 최소 상태 파일 검사 |
| 실제 Codex Host 라우팅 | 통과 | 명시 선택, 연속성, 명시 Project 선택, `hold`가 모델 실행 전에 차단됨, 자리표시자 선택이 경고로 처리됨 |
| Orca 계획·결과 수집 | 합성 검증 통과 | 계획·수집 CLI와 계약 매핑만 확인. 실제 Orca 실행은 의도적으로 포함하지 않으며 미검증 |
| interactive TUI의 차단 사유 표시 | `NOT_VERIFIED` | Host 차단 자체와 모델 미실행은 확인했지만 화면 표시 방식은 확인하지 않음 |
| 실제 하위 Agent 실행·Handoff | `NOT_VERIFIED` | custom Agent 노출은 확인했지만 실제 생성·전환·결과 귀속은 별도 수동 게이트 |
| Windows 실제 실행 | `NOT_VERIFIED` | ACL, 경로 identity, Hook 신뢰와 화면 동작을 확인하지 않음. 이후 CI `validate-windows` Job에서 자동 테스트만 통과 |

합성 Hook 검사는 실제 Codex Host의 프로젝트 신뢰나 사용자 인터페이스를 입증하지 않습니다. 반대로 위 실제 Host 검사는 표에 적은 다섯 동작만 입증하며, 실제 하위 Agent 실행·Handoff나 interactive TUI의 차단 사유 표시까지 확장해서 해석하지 않습니다.

## 알려진 제한 및 후속 방향

- 현재 실제 실행 연결은 Codex CLI Adapter에 한정됩니다. Orca Adapter는 계획·결과 수집 전용이며 Orca 프로세스를 시작하지 않습니다.
- Hook은 Registry 기반 선택을 Context로 전달하지만 자체적으로 하위 Agent를 실행하거나 발화자를 바꾸지 않습니다.
- MAI 저장소 밖에서 Route Hook을 쓰려면 사용자가 검토한 사용자 범위 Wrapper와 프로젝트 신뢰가 필요합니다. 중첩 Git 저장소는 바깥 저장소의 신뢰를 상속한다고 가정하지 않습니다.
- 실제 Host에서 다섯 라우팅 동작은 확인했지만 interactive TUI의 차단 사유 표시, 실제 하위 Agent 실행·Handoff와 Windows 동작은 확인하지 않았습니다.
- Windows에서는 개인 설정 파일 ACL과 POSIX descriptor hardening을 적용하지 않습니다.
- 외부 쓰기 Adapter, 분산 상태 저장소, 개인 프로파일 UI 및 사용자 데이터 관리 기능은 포함하지 않습니다.
- 2026-11-29부터 [MIT 라이선스](../LICENSE)를 적용합니다. 제3자 파일을 추가할 때는 해당 파일의 라이선스와 재배포 조건을 먼저 확인합니다.
