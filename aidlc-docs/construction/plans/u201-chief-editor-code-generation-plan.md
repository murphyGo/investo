# u201 · 기사형 v3 총괄 편집과 동일 입력 비교

2026-12-02 · Code Generation · 기능 구현 및 검증 · 선행 u167–u173, u184–u186

## 목표와 범위

한국어 시황 한 판의 선정·순서·집필을 한 편집 역할이 책임진다. 같은 v3 경로에서 기존 편집과 총괄 편집을 나란히 검증할 수 있게 한다. 기존 u185의 근거별 주장과 u186의 의미 검토를 재사용한다. API, 피드 추가, 새 배포·알림 서비스, 기존 발행본 재작성은 범위 밖이다. [기능 설계](../u201-chief-editor/design-brief.md)

## 단계 결정

기능 설계를 수행했다. 첫 호출의 권한, 필수 후보, 조용한 날의 결과, 근거 없는 연결의 실패 기준을 정했다. 비기능 설계도 수행했다. 처리 시간과 호출 수·비공개 자료 경계·과거 호환은 기존 계약을 사용하고, 동일 입력 지문과 비공개 두 판의 예산을 명시했다. 인프라는 기존 실행기·발행기와 로컬 저장을 사용한다.

## 인수 기준과 구현 순서

- [x] AC1. 첫 분류 호출 안에서 전달된 문서의 선정/제외와 사유가 닫힌 값으로 검증된다. 누락·중복·출처 불일치와 필수 사실 유실을 거부한다.
- [x] AC2. 기계적인 신뢰·용량 검사를 유지하면서 통과한 기사들은 편집 순서를 따른다. 같은 순서와 선정 이유가 작성·독립 검토·수정에 전달된다.
- [x] AC3. 독립 검토는 전체 지면의 리드·반복·무관한 세부 사항을 지적할 수 있다. 위험한 인과는 차단하고 허용된 수정은 한 번만 수행한다. 정상 시장을 독립적으로 처리한다.
- [x] AC4. 같은 데이터로 두 방식을 실행하는 비공개 CLI와 단독 미리보기에서 기존 생성/검증/봉인 경로를 사용한다. 호출 수, 자료 일치 여부, 실패와 0건, 블라인드 원고를 구분한다.
- [x] AC5. 기존 편집·새 정책 통합 회귀, 실제 입력 확인, 독립 교차 검증 및 시험 기록.

## 실행과 검증

저장소 루트의 Python 환경에서 아래 명령을 실행한다.

```sh
.venv/bin/python scripts/compare_briefing_editors.py --help
.venv/bin/python scripts/compare_briefing_editors.py --snapshot "$SNAPSHOT" --check-input
.venv/bin/python scripts/compare_briefing_editors.py --snapshot "$SNAPSHOT" --history-checkout "$HISTORY_CHECKOUT" --output-dir .tmp/chief-comparison-01 --model "$MODEL" --codex-home "$DEDICATED_AUTH" --codex-binary "$QUALIFIED_BINARY"
.venv/bin/python -m pytest -q tests/unit/briefing/test_chief_editor_selection.py tests/unit/briefing/test_chief_editor_composition.py tests/integration/test_chief_editor_edition.py tests/integration/test_compare_briefing_editors.py tests/integration/test_event_article_acceptance_u186.py
```

`SNAPSHOT`은 한 시장·날짜의 보관 자료이며 출력 디렉터리는 새 경로여야 한다. HISTORY_CHECKOUT은 캡처의 manifest가 가리키는 원장 커밋에 고정한 로컬 Git 트리다. 생략하면 이력이 미확정으로 기록된다. 실모델 실행에는 프로젝트의 검토된 CLI와 전용 인증이 필요하다. 좋아진 정도는 실행 시간이나 테스트 수로 대체할 수 없으므로 실모델 짝비교·사람 수용 결과를 구현 검증과 별도로 기록한다.

[교차 검수 결과와 실제 자료 재생의 범위](../../../docs/cross-checks/2026-12-02-u201-chief-editor.md)
