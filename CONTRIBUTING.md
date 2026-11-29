# 기여 안내

저장소의 작업 수명주기는 AGENTS.md와 .codex/WORKFLOW.md에 정의되어 있습니다. 프로젝트별 명령, 역할 및 데이터 경계는 .codex/PROJECT_PROFILE.md에서 관리합니다. 기여한 내용은 [MIT 라이선스](LICENSE)로 제공됩니다.

## 개발 환경

Core는 Python 3.10 이상의 표준 라이브러리만 사용합니다. 별도 의존성 설치가 없습니다.

```sh
python -m unittest discover -s tests -v   # 계약 및 회귀 테스트
python scripts/validate_repo.py           # 문서·정책·Schema·버전 검사
python -m agent_runtime validate          # Agent Registry 검사
git diff --check                          # 공백 오류 검사
```

CI는 같은 명령을 Linux(`validate`), macOS(`validate-macos`), Windows(`validate-windows`)에서 실행합니다. 텍스트 파일을 읽고 쓸 때는 항상 `encoding="utf-8"`을 명시하세요. Windows 기본 인코딩은 UTF-8이 아닙니다.

## 데이터 경계

공개 저장소에는 다음을 넣지 않습니다. 테스트와 예제에는 `sample-` 식별자와 `/path/to/` 같은 합성 값만 사용합니다.

- 실제 프롬프트, 대화 기록, 자격 증명, 개인 연락처
- 개인 페르소나 설정, 개인 프로젝트 오버레이, 실제 프로젝트·캐릭터 이름
- 로컬 절대 경로와 생성된 빌드·캐시 파일

## 변경 절차

1. 기존 작업과 기본 브랜치를 확인합니다.
2. 범위를 한정한 작업 브랜치에서 수정합니다.
3. 관련 프로젝트 검증과 Pull Request 필수 검증을 실행합니다.
4. 사용자에게 보이는 변경은 CHANGELOG.md의 `## 미출시` 섹션에 한 항목으로 기록합니다.
5. 작업 브랜치를 커밋·푸시하고 Pull Request를 생성하거나 갱신합니다. 설명은 Pull Request 템플릿의 항목을 채웁니다.
6. 필수 검증이 통과하고 수동 게이트가 없을 때 병합합니다.
7. 병합된 기본 브랜치를 확인하고 결과를 보고합니다.

한 번의 검토로 검증할 수 있도록 변경을 하나의 논리적 단위로 유지합니다. 관계없는 변경은 별도 Pull Request로 분리합니다.

## 릴리스

버전은 [Semantic Versioning](https://semver.org/)을 따르며 `agent_runtime.__version__`이 기준입니다. `python -m agent_runtime --version`으로 확인합니다.

1. 릴리스 Pull Request에서 `agent_runtime/__init__.py`의 `__version__`을 올리고, CHANGELOG.md의 `## 미출시` 항목을 `## X.Y.Z — YYYY-MM-DD` 섹션으로 옮깁니다. 비어 있는 `## 미출시` 섹션은 남겨 둡니다. `scripts/validate_repo.py`는 `__version__`이 가장 위의 릴리스 섹션과 같은지 검사합니다.
2. 병합한 뒤 main의 병합 Commit에 annotated 태그 `vX.Y.Z`를 만들고 푸시합니다.
3. 태그 푸시가 `.github/workflows/release.yml`을 실행합니다. 이 Workflow는 태그가 `__version__`과 같은지, CHANGELOG 섹션이 있는지, 태그 Commit이 main에 있는지 확인하고 전체 검증을 다시 실행합니다. 모두 통과하면 해당 CHANGELOG 섹션으로 GitHub Release를 만듭니다. 같은 태그의 Release가 이미 있으면 바꾸지 않습니다.

릴리스 노트에 들어갈 내용은 `python scripts/release_notes.py --tag vX.Y.Z`로 미리 볼 수 있습니다. 실제 Codex Host 등 수동 검사를 하지 않은 항목은 .codex/PROJECT_PROFILE.md의 릴리스 조건에 따라 릴리스 노트나 문서에 미검증으로 표시합니다.
