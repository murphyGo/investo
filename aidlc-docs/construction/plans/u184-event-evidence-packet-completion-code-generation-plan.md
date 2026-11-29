# u184 Code Generation Plan — 사건 근거 패킷과 원문 보강 연결

2026-10-26. **개발 승인·구현 진행.** 사용자 요청은 실제 자동 기사의 충분한 내용을 위한 설계·아키텍팅이다. 이번 문서는 live HTTP/production 활성화 증거가 아니다.

## 문제·목표·범위

실제 preview `40186613927`은15개 뉴스 입력 뒤125자 기사1개만 남았다. preview는 원문 보강을 호출하지 않고 production은 v2에만 연결한다. source excerpt1,200자와 Stage2 optional allocation은 필요한 설명 근거를 보장하지 않는다. 기존 수집·u161 body·u167 context에 **v3 공통 preparation + 사건별 packet**을 연결한다.

Coverage: US-001/002/007/008; FR-001/002/017/021/023/024; NFR-001/002/003/005/006/007/008. u160/u161/u165/u167/u168/u173 확장이다. canonical identity, human acceptance, 새 provider/유료 API, public raw archive, 새 crawler, 별도 source ledger는 범위 밖이다.

## 설계·의존성과 module map

Functional Design/NFR **EXECUTE — 공통 설계 작성됨**: [처리](../event-news-v3-content-20261026/functional-design/business-logic-model.md), [규칙](../event-news-v3-content-20261026/functional-design/business-rules.md), [타입](../event-news-v3-content-20261026/functional-design/domain-entities.md), [NFR](../event-news-v3-content-20261026/nfr-requirements/nfr-requirements.md). 반복되는 별도 FD를 만들지 않는다.

기존 `models/enrichment.py`, `sources/event_evidence.py::enrich_event_evidence`, `orchestrator/pipeline.py::_enrich_collected_events/CollectStage`, `orchestrator/event_preview.py`, `scripts/preview_event_briefing.py`, `briefing/event_context.py`, `_internal/event_context.py`를 읽는다. 신규 `orchestrator/event_evidence.py`, `models/event_article.py`에 각각 공통 준비·private packet 타입을 둔다. sources와 briefing 사이를 orchestrator가 연결한다.

offline 설계 구현은 기존 u167/u168으로 착수 가능하다. live source별 확대는 u173 qualification 및 u161 source policy가 선행조건이다. u185는 packet 계약을 소비한다. renderer나 evaluation이 HTTP를 호출하지 않는다.

## 구현 순서

- [x] **Step1 — 타입·정책**: immutable Passage/Question/Packet, profile 기본role_v1, preview enrichment 기본off와 별도 capability/allowlist/policy hash를 추가한다. 기존 active capability는 보존한다. max6 HTTP/run·20초·6,000자 확대와 old1,200자 path를 명시적으로 분기한다.
- [x] **Step2 — 공통 preparation**: 기존 orchestration만 공유 함수로 옮겨 preview와 production에 연결한다. 실제 production dispatch/default는 바꾸지 않는다. 전체 run에서 body6회 한도를 공유하며 시장마다6회를 새로 배정하지 않는다. off/shadow/replay에서는 새 HTTP0회, source 실패는 원래 outcome 유지다.
- [x] **Step3 — passage 추출과 input**: qualified selector의 완결 문단·attribution/조건/negation offset을 보존한다. Stage1 24KiB 실전송/source-diverse input과 synopsis를 검증한다. title-only와 body available을 구별하고 source·중복 문서·순서에 결정론적 결과를 낸다.
- [x] **Step4 — packet/질문/Stage2 배정**: u168 identity binding 뒤 existing editorial order로 core→필수 설명→선택 설명을 배정한다. Stage2 evidence48KiB/전체64KiB를 계산하고 누락 refs·후순위 budget_deferred·conflicting evidence를 기록한다. selection/packing으로 사라진 정보를 source_empty로 바꾸지 않는다.
- [ ] **Step5 — source별 확장 검증**: [8개 source handoff](../event-news-v3-content-20261026/acceptance-and-handoff.md)의 기존 source별 access/rights/selector/retention fixture를 대조한다. 허용된 기존 국내 정책/DART/SEC filing source에 필요한 bounded enum/selector만 추가한다. 근거 없는 endpoint를 발명하지 않는다. 각 substep의 qualified/blocked와 미해결 슬롯을 적고 blocked 상태에서는 해당 live 경로를 열지 않는다.
- [x] **Step6 — 검증·인계**: 아래 tests와 module boundary/static 검증, shared HTTP budget·source privacy 회귀를 완료한다. 실제 rights/parser 증거가 필요한 Step5가 남으면6/6로 보고하지 않는다. exact SHA/packet manifest/남은 qualification을 u185/u173/u172에 전달한다.

## Acceptance Criteria

1. **AC-184.1**: 같은 collection·clock·policy 입력의 preview/production preparation이 같은 packet hash를 만들며 source outcomes·기존 cursor는 변하지 않는다.
2. **AC-184.2**: off/shadow/replay/unqualified에서 새 HTTP0; qualified preview만 닫힌 host/path의 run당6회/20초/동시2/500KiB를 지킨다. redirect도 request에 포함한다.
3. **AC-184.3**: 원문1200자 이후의 중요한 조건·배경을 완결 passage로 전달하는 양성과 잘린 부정/다른 revision/잘못된 event를 거절하는 음성이 통과한다.
4. **AC-184.4**: Stage1/2 실전송 cap을 metadata 포함 지키며 required fact와 핵심 설명 근거는 모두 전송하거나 사건이 명시적으로 deferred다. raw ref가 남고 실제 text가 빠진 성공은 없다.
5. **AC-184.5**: source별 qualification/retention 상태와 actual packet coverage가 다르게 보고되고 blocked를 verified로 승격하지 않는다. 필요한 live source substep이 없으면 미완료다.
6. **AC-184.6**: 입력 순서/중복 변화·timeout·본문 실패에도 stable IDs/hash, feed fallback과 유효 sibling을 보존하고 private raw가 공개 serializer/log에 나오지 않는다.

## Tests / Validation

기존: `tests/unit/sources/test_event_evidence.py`, `tests/unit/briefing/test_event_context_refs_v3.py`, `tests/unit/models/test_event_context_v3.py`, `tests/integration/test_event_context_handoff_v3.py`, `tests/unit/orchestrator/test_event_preview_boundary.py`, `tests/unit/orchestrator/test_event_preview_encryption.py`.

신규 Step1–5: `tests/unit/orchestrator/test_event_evidence_preparation_u184.py`, `tests/unit/briefing/test_event_packet_budget_u184.py`, `tests/integration/test_event_article_acceptance_u186.py`. 최초 계획의 별도 model/handoff 파일은 이 회귀에 통합했다. AC1/2→preparation/handoff, AC3/4→packet/budget, AC5/6→model/source/boundary에서 검증한다.

재검증은 `uv sync --extra dev --extra docs --extra sector --extra operations`, 위 파일에 대한 `uv run python -m pytest -q`, `uv run ruff check src tests scripts`, `uv run ruff format --check src tests scripts`, `uv run mypy src`, `git diff --check`를 수행한다. 정확한 통합 SHA의 full/policy/docs gate와 live source 수용은 [공통 인수](../event-news-v3-content-20261026/acceptance-and-handoff.md)에서 결속하고, 실제 결과는 [구현 기록](../event-news-v3-content-20261026/implementation-evidence.md)을 따른다.


## 2026-10-26 개발 승인과 실행

사용자 개발/계속 진행 지시로 공통 FD/NFR를 구현 기준으로 채택했다. Functional Design/NFR Requirements는 작성 완료·승인 적용, 신규 인프라는 불필요하며 기존 CLI/auth/단일 finalizer를 유지한다. [구현·검증 기록](../event-news-v3-content-20261026/implementation-evidence.md)을 따른다. 기존 “현재 설계/테스트 미작성” 서술은 최초 계획 시점의 이력이다.

실제 생성된 테스트 경로는 `tests/unit/orchestrator/test_event_evidence_preparation_u184.py`, `tests/unit/briefing/test_event_packet_budget_u184.py`, `tests/unit/briefing/test_event_article_budget_u186.py`, `tests/unit/briefing/test_event_article_review_u186.py`, `tests/unit/publisher/test_event_article_projection_u185.py`, `tests/integration/test_event_article_acceptance_u186.py`다. 기존 계획의 미생성 별도 테스트 파일 역할을 이 경로들에 통합했고, nonexistent target을 검증 명령으로 실행하지 않는다. 실제 source·사람·운영 인수는 기존u172/u173의 별도 gate다.


## 2026-10-28 Step5 source별 후속

기존 허용Fed body2건은 현재허용scope에서 다시확인했고 u173정책/발언2slot의 필수field를 source-owned ref로 재생했다. domestic/DART/SEC추가범위는미완료다. 특히 기존 SEC companyfacts의 normalized summary는 단위와 concept별 filing accession을 보존하지 않으므로 API성공을 actual slot준비로 세지 않는다. 기존응답을 소비하는opt-in typed evidence 보강과 unit/period/accession/status·snapshot시각의 원문대조가 필요하다. 새HTTP/provider/default v2변경은이번 작업에없다. [실제 검수와 인계](../event-v3-acceptance-20261028/review.md).

## 2026-10-30 Step5 — 기존 DART 원문 점검 준비

기존 FD/NFR의 source별 qualification, NFR-002/003/008 및 R13 비공개 evidence 경계를 재사용한다. 새 provider·키 등록·production capability는 추가하지 않는다. 공식 OpenDART 원본 XML API의 단일 공시를 확인하는 전용 수동 probe와 private workflow template을 작성했다. 고정 host/path, 요청1회·no redirect/retry, HTTP8초/전체20초, 압축·총 해제 각각500KiB,16XML/20,000nodes/depth256, defusedxml·credential echo 거절·ignored0700/0600·recipient 사전 암호화 확인·ciphertext1일보관을 검증한다.

로컬 키 부재 CLI는 HTTP0/exit1이며 실제 DART 응답·parser/fact/selector qualification은 미실행이다. reviewed code 전달 뒤 기존 GitHub secret으로 원문1건을 비공개 점검하고 결과에 따라 기존 DART source 보강 범위를 결정한다. Step5는 미완료로 유지한다.

실제 crypto 분류 입력14건의 승인 수령 문법 보완(0→1 runtime-valid frame), 도메인 마침표와 전체 문장의 조건/귀속 보존, 미국 `Semiweekly`의 unsupported 숫자 변환 방지 지침도 후속 실패 수리로 반영했다. 새 모델/기사/사람 수용은 증가하지 않는다. [2026-10-30 세션](../../../docs/sessions/2026-10-30-event-v3-source-followup.md)과 [검증](../../../docs/cross-checks/2026-10-30-v3-source-followup.md)을 따른다.

### 실제 원문 점검 후속

private40926975241의 DART1GET/HTTP200에서 ZIP13,524/XML79,039bytes·980nodes 원본을 확보했다. 정정된 전환사채 발행 결정으로, 정정 전후 열·다른 차수·미래 발행 계획을 분리해야 한다. 다섯 field 후보는 있으나 versioned bounded parser/정확한 refs·rights/clock·fixture/factory 검증은 미완료다. body 경로를 열거나 Step5를 완료로 올리지 않았다. [실제 검수](../../../docs/cross-checks/2026-10-30-v3-runtime-validation.md).


### 2026-11-11 — DART parser bounded substep

기존 Step4/Step5 중 원문6.4기재정정parser와5필수field의오프라인C2매핑을구현·검수했다. [설계/실행](../event-v3-acceptance-20261028/dart-parser-20261111/plan.md), [검수](../../../docs/cross-checks/2026-11-11-dart-document-parser.md). reconstructedlisting/회사코드와명시offlineclock한계를기록하며source/runtime자격·live경로·운영은승격하지않는다. 나머지source별미완료로상위Step전체checkbox는유지한다.


### 2026-11-17 — DART bounded local qualification

현재 API의 과거 지원 정정공시2GET/200·실제수신 clock·5slot25refs/29XML을 독립 대조했고 local3/8·runtime0/activationfalse로 갱신했다. superseded 표지를 보존하며 현재 발행조건/완료나 live 연결을 뜻하지 않는다. 다른5source와 이 단계 전체 수용은 미완료다. 최종 metadata/ops CI와 인계는 [후속 계획](../event-v3-acceptance-20261028/dart-qualification-20261116/plan.md)에 기록한다.


### 2026-11-17 — DART qualification 최종 CI

[b49752b8 전체 CI](https://github.com/murphyGo/investo/actions/runs/43896888436) 8,021PASS/1skip·정적/정책/docs PASS. bounded local3/runtime0·superseded 한정과 상위 단계/운영 미완료를 유지한다.


## 2026-11-21 — DART 공통 준비 실측·차단 경계

동일 prepare_event_evidence의 명시적 preview 연결과 exacteff7/CI43915660414 8,087PASS/1skip를 완료했다. 실제44781000456은4GET/200·1.401445초이며 과거target은latest목록missing/XML0, 별도최신candidate는as_observed 후정정표mismatch로거절됐다. native0/차단2·classifier선정0·모델/게시/알림/ledger/cursor0, 원문은private암호문과0700/0600에보관했다. [세션](../../../docs/sessions/2026-11-17-dart-shared-preparation.md), [증거](../event-v3-acceptance-20261028/dart-preparation-20261117/evidence.json). 공통연결구현과실제차단검증만완료하며local3/8/runtime0/activationfalse·상위Step미완료를유지한다. 다음은보관된새정정표변형의필수field/locator/정정후값을별도검수하고versionedparser지원범위를판정하는후속이다. 기존parser를완화하거나현재실행을positive인수로세지않는다.


## 2026-11-23 — 일정 정정 공통 준비·실제 비게시 검증 완료

[하위계획](../event-v3-acceptance-20261028/dart-schedule-runtime-20261123/plan.md)5/5. schedule 전용 parser/자격·공통 준비 연결과 정확한3eafd2bc/CI45056435819(8,147PASS/1skip)를 완료했다. 실제45059739620에서4GET/200·2.039706초, 일정 정정1건5slot/22refs/76XML·661자/native1을 확보하고 원래 과거공시의 latest missing 차단을 보존했다. 독립 실측 재생 C0/H0/M0/L0. 전용 진단만 반영, 모델/게시/알림/ledger/cursor0이며 다른 작업의 main/production pin은 보존했다. canonical local3/8·runtime0/activationfalse와 상위Step 전체 미완료는 유지한다. [검수](../../../docs/cross-checks/2026-11-23-dart-schedule-runtime.md).


2026-11-23 기사 preview 후속: 명시적 DART schedule 연결·실제 검수 중 core-only 상세 오판을 발견해 brief 상한으로 수리했다. exact5d9885d2/CI45123784115(8,238PASS/1skip)·실제45125524648(3calls/brief_ready1/detailed0)과 독립C/H/M/L0이다. 현재지원DART기사양성0·human0/12·v3예약0 및 이 상위 plan의 남은 수용 단계는 유지한다. [하위계획/증거](../event-v3-acceptance-20261028/article-preview-20261123/plan.md).


2026-11-23 신탁계약 해지 결정 후속: explicit trust-termination6.2와 개별 준비를 구현했다. CI45150453547/4737ec42 8316PASS/1skip·JS39. 실제45152929626 현재목록N/Y+XML3GET/model0/native1/5slots29refs32XMLbindings/945자 및 독립 검수 통과. 일반 기사45143245424는지원양식0/DART HTTP0·단신1/상세0/source_limited로 별도 유지한다. 하위계획5/5만 완료하며 해당 부모 단계는 계속미완료다. [인계](../event-v3-acceptance-20261028/dart-trust-termination-20261123/handoff.json).


### 2026-11-26 bounded DART discovery 후속

39f75729/CI45812557093(8361PASS1skip)과실제45814759782에서지원profile선정→cap전발견·실제48행중1건을검증했다. 초기전체행접수번호날짜가정오류를수정했고기존선택identity/Y/XML은보존한다. 최종3GET/model1,원문날짜표기·주석길이가기존계약밖이라본문/native/기사양성0·source_limited다. discovery양성1만인정하며본Step·unit전체를완료하지않는다. 다음은관측된날짜표기와328자전체주석의별도bounded지원·자격/현재기사검증이다. [인계](../event-v3-acceptance-20261028/dart-discovery-20261126/handoff.json).

### 2026-11-29 — DART 신탁계약 해지 공시 날짜와 주석

실제 공시의 날짜 4개와 주석 328자 전체를 본문 및 기사 모델 입력에서 확인했다. 11월 26일자 재검증은 상세 기사 0건, 11월 29일자는 해당 양식 0건과 다른 뉴스의 상태 검증 실패로 종료됐다. 당일 상세 기사 검증은 계속 열린 상태다.

[검증 기록](../event-v3-acceptance-20261028/dart-trust-notes-20261129/handoff.json)

### 2026-11-29 — 국내 주식 상장 요건 완화 결정 문형 검증

11월 29일 국내 주식 미리보기에서 거부된 상장 요건 완화 결정 문형을 수정했다. 보관 응답에서 결정 사실 1건을 재현했고, 새 비공개 실행 46270778335에서 실제 모델이 같은 문형을 선택해 시장 뉴스 단신 1건을 생성했다. 본문에 결정과 조건이 남았다. 당일 OpenDART B001은 0건으로 상세 기사 대조는 미완료다. 전체 CI 46245672157은 Python 8,425개 통과·1개 건너뜀, JavaScript 39개 통과였다.

[검증 결과](../event-v3-acceptance-20261028/korean-decision-20261129/handoff.json)
