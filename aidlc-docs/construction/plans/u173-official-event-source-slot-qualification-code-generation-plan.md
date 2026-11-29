# Code Generation Plan: u173 official-event-source-slot-qualification

**Date**: 2026-10-10 KST. **Unit**: u173. **Stage**: Code Generation — native implementation and acceptance handoff. **Status**: In progress — 6/7; private parser capture pending (2026-10-12)

**Source**: 2026-10-10 사건 중심 이상향 분석, u161 official evidence와 source reliability 검토. **Dependencies**: u167 typed chunk 출력. 공식 증거 탐색/기존 파서 진단은 독립 가능. [설계 및 AC](../u173-official-event-source-slot-qualification/design-brief.md), [공통 계약 C2/C7](../event-news-v3/contracts.md).

## Problem Statement

정책 결정, 실적 actual/guidance, 국내 공시의 구체적인 변화가 기존 입력의 어느 slot에서 확보되는지 검증한다. 소스가 공식이거나 200을 반환한다는 사실과 공개 사용 권리·핵심 내용·실제 사건 시각·운영 접근을 구분한다. 결과는 exact verified/blocked qualification이며 신규 adapter, 권리 또는 production recovery를 발명하지 않는다.

## Goal

8개 정보 슬롯을 현재 근거로 verified/blocked 판정하고 typed chunk 매핑과 후속 owner를 제공한다. qualification 완료와 source 확보·운영 활성화를 구별한다.

## Existing Coverage / Deduplication

u161 `models/enrichment.py`, `sources/event_evidence.py`, `ops/event_source_qualification.json`과 현재 adapter/private fixture 절차를 확장한다. source 등록/tier/routing은 `_internal/source_specs.py`의 단일 출처를 유지한다. u165 failed/zero/skipped와 feed lifecycle, u166 가격 source, u172 사람 점수/운영 cutover는 각 owner에 남긴다. qualification-only matrix는 두 번째 adapter registry나 body HTTP 허용목록이 아니다.

## Scope Boundary

In scope: 기존 8개 named slot 조사, 현재 공식 access/rights/schema 증거, `src/investo/models/enrichment.py`의 frozen `SourceSlotQualification/SourceSlotQualificationSet/EndpointScope`, `sources/event_evidence.py`의 bounded loader/기존 파서 기반 u167 chunk 매핑, planned `ops/event_source_slot_qualification.json`, `scripts/check_event_source_slots.py`, synthetic fixture와 private evidence handoff.

Out of scope: 신규 source module 등록, provider 대체, body endpoint 자동 확대, commercial scraping, credential 도입/값 저장, production pin/HTTP/cursor 활성화, source 장애 복구 완료 선언. 기존 adapter defect가 드러나면 이 unit에서 임의 확장하지 않고 u165/u161 또는 별도 reviewed source plan에 handoff한다.

## Stage Decision

Functional Design / NFR Requirements는 **REQUIRED**다. design-brief의 schema, 8개 slot, verified/blocked, 권리/시간/ref 조건과 NF-173.1–4를 승인한 뒤 구현한다. 별도 infrastructure는 도입하지 않는다. 새 adapter/infrastructure 필요성은 qualification의 결론이지 이 계획의 구현 허가가 아니다.

## Fixed Contracts / Migration

설계의 source-slot JSON schema 1, 최대 64row/64KiB, immutable outcome, closed reason codes와 v3 chunk budgets를 그대로 따른다. `ops/event_source_qualification.json` / `SourceQualification(status=qualified|blocked|rejected)`는 기존 body runtime owner로 유지한다. 새 `status=verified|blocked`를 해당 타입으로 coercion하지 않으며, existing manifest를 migration하거나 enrichment capability를 올리지 않는다. u167이 전달한 typed chunks만 소비하고 C2 time/support semantics를 source별로 재정의하지 않는다.

## Implementation Steps

- [x] **Step 1 — Current evidence와 matrix**: 8개 named slot의 source/path/actual data/rights/precision을 조사한다. Fed/CFTC의 과거 scoped qualification, SEC body 403/commercial blocked, FSC 수리와 upstream 503, API/feed와 새 body를 분리한다. 현재 조회가 없으면 blocked/access.not_verified다.
- [x] **Step 2 — Qualification DTO**: `models/enrichment.py`에 `SourceSlotQualification/SourceSlotQualificationSet`과 evidence/slot/source/path/hash/precision validation을 추가한다. runtime/GHA probe와 activation readiness를 별도 필드로 둔다. 기존 EnrichmentPolicy와 SourceQualification bytes/제한은 유지한다.
- [x] **Step 3 — 독립 offline checker**: `scripts/check_event_source_slots.py --manifest ops/event_source_slot_qualification.json`을 만들고 bounded loader, duplicate, forged verified, verified의 missing rights, unknown slot, path mismatch를 검사한다. 미확인 정보를 정확하게 나타낸 정상 blocked row는 허용한다. script는 network/LLM/archive/notify/ledger/cursor I/O를 하지 않는다. 출력은 source/slot/status/closed code/count뿐이다.
- [ ] **Step 4 — u167 mapping과 fixture**: 실제로 존재하는 parser output을 C2 typedchunk로 매핑한다. facts/comparison/time과meaning/reaction/follow-up을 독립 검증하고 없는 내용을 만들지 않는다. 합성 양성/음성과 허용된 private capture 재생을 분리한다.
- [x] **Step 5 — Qualification conclusions**: 정책/실적/국내 공시별 verified/blocked, useful slot, unsupported slot, 현재 접근/권리/schema와 runtime probe 상태를 공개 요약한다. 신규 source/path/provider가 필요한 경우 별도 등록/인증/비용/권리/window/consumer 설계를 handoff한다. 전부 blocked도 유효한 판정이며 운영 복구는 별도다.
- [x] **Step 6 — 코드/문서 검증**: focused/full/static/policy/docs와 44개 source parity, v2 compatibility, private fixture, budget negative를 통과한다. independent review와 AC-173.1–8을 대조한다. source 준비와 qualification tooling 완료를 별도 상태로 기록한다.
- [x] **Step 7 — 후속 운영 handoff**: 현재 reviewed runtime에서 GHA access/parser/useful rows/권리를 확인해야 하는 목록, u161 body capability와 u160 cursor의 별도 승인, u172가 소비할 source 상태를 인계한다. 실제 adapter/activation/예약 회복을 이 계획의 자동 완료로 만들지 않는다.

## Acceptance Criteria

AC-173.1–8은 [설계의 번호별 수용 기준](../u173-official-event-source-slot-qualification/design-brief.md#수용-기준)을 그대로 따른다. 단위 완료는 근거 있는 verified/blocked qualification과 reusable model/tool/fixture handoff다. 필요한 slot이 blocked이면 v3의 해당 source 준비는 미완료로 남긴다.

## Tests / Validation

기존 verified target: `tests/unit/sources/test_event_evidence.py`, `test_feed_event_evidence.py`, `test_source_specs.py`, `test_plugin_contract.py`, `test_sec_company_facts.py`, `test_sec_edgar_8k.py`, `test_dart_disclosure.py`, `test_nasdaq_earnings_calendar.py`, `tests/integration/test_event_enrichment.py`. u161 body tests는 기존 loader/bounds/activation 불변을 확인하며 각 슬롯의 현재 live access를 대신하지 않는다.

Step 2–4에서 신규 `tests/unit/models/test_source_slot_qualification_u173.py`, `tests/unit/sources/test_event_source_slot_mapping_u173.py`, `tests/integration/test_event_source_slot_checker_u173.py`와 `tests/fixtures/event_source_slots/`를 만든다. source checks는 사람 semantic corpus와 독립 실행되어야 한다. missing required slot/rights unknown은 판정 row를 blocked로 만들고, 정상 blocked row 자체는 checker error나 qualified count가 아니다.

```sh
uv sync --extra dev --extra docs --extra sector
uv run python -m pytest -q tests/unit/sources/test_event_evidence.py tests/unit/sources/test_feed_event_evidence.py tests/unit/sources/test_source_specs.py tests/unit/sources/test_plugin_contract.py tests/unit/sources/test_sec_company_facts.py tests/unit/sources/test_sec_edgar_8k.py tests/unit/sources/test_dart_disclosure.py tests/unit/sources/test_nasdaq_earnings_calendar.py tests/integration/test_event_enrichment.py tests/unit/models/test_source_slot_qualification_u173.py tests/unit/sources/test_event_source_slot_mapping_u173.py tests/integration/test_event_source_slot_checker_u173.py
uv run python scripts/check_event_source_slots.py --manifest ops/event_source_slot_qualification.json
uv run python -m pytest
uv run ruff check src tests scripts
uv run ruff format --check src tests scripts
uv run mypy src
uv run python scripts/check_no_paid_apis.py
uv run python scripts/check_no_anthropic_sdk.py
uv run python scripts/check_curated_assets.py
uv run python scripts/check_image_store.py
uv run mkdocs build --strict
uv run python scripts/check_material_theme_contract.py
git diff --check
```

공식 source probe는 현재 공식 discovery와 approved source/path에서 bounded read로 별도 기록한다. public rights/raw private fixture/runtime credential/GHA를 offline PASS로 대체하지 않는다. 위 신규 target/tool/manifest는 Step 2–4에서 만들기 전까지 계획 경로이며 현재 실행 증거가 아니다.

## Non-Goals / Handoff

세계 뉴스 포착률 보장, source 수 늘리기, blocked 접근 우회, 타 언론 대체, 사람 점수 발급, 공개 기사 원문 저장과 현재 운영 변경은 범위 밖이다. Handoff는 8개 slot 판정 matrix, evidence hash/official rights/path, parser/typed chunk mapping, blocked exact reason, verified scope와 미완료 runtime/adapter owner다. 현재 문서는 설계 초안이며 새로운 source qualification이나 실제 복구를 선언하지 않는다.

## 2026-10-12 실행 증거

사용자의 개발·계속 진행·커밋/푸시 지시를 적용했다. native 구현 SHA `ca631e245d0341c09ea1671c32c4286dbd2c9c3a`, 원격 UI/섹터 통합 기준 `55c00fc85e2828f62cd69d5583afd3761ef86d45`.

In progress — 6/7; private parser capture pending. [공통 검증](../event-news-v3/implementation-evidence.md), [번호별 AC 대조](../../../docs/cross-checks/2026-10-12-event-news-v3.md), [private 수용·전환 handoff](../event-news-v3/private-acceptance-and-cutover-runbook.md). 구현과 실제 사람/운영 수용을 구별하며 v3 active는 false다.

2026-10-25: 기존 Fed/CFTC feed 실제 응답 6개와 normalized item 36개를 private capture하고 u167 typed factory·원문 span 84개 대조를 통과했다. FSC adapter는 실패했다. [count/hash와 제한](../u173-official-event-source-slot-qualification/qualification-conclusions.md#2026-10-25-실제-feed-parser-capture). 전체 필수 slot·rights·body·runtime의 성공은 아니므로 Step 4와 verified 0/8을 유지한다.

## 2026-10-26 article_v2 source 인계

[u184](u184-event-evidence-packet-completion-code-generation-plan.md)는 existing source의 v3 preparation/passages/packet을 확장한다. 본 유닛은 access/rights/parser/retention/필수slot/runtime의 qualification owner로 남는다. 1,200→6,000자 private excerpt 범위와 해당 selector revision을 기존 qualification으로 자동 허용하지 않는다. 국내 정책/DART/SEC filing의 필요한 본문 확장은 source별 bounded substep으로 u184에 인계하고 미확인 endpoint/body권한은 blocked를 유지한다. 기존6/7·verified0/8은 그대로이며 [8개 slot별 인계](../event-news-v3-content-20261026/acceptance-and-handoff.md)를 적용한다.


## 2026-10-28 Step4 재개

기존 허용 Fed body의 actual2sample/필수field5개를 승인fixture·matrixhash에 결속해 재생했다. 로컬slot은2verified/6blocked, runtime.not_run/activationfalse다. private capture checker와 변조·경로·권한·symlink 회귀를추가했고 독립QA 잔여C/H/M0이다. 나머지source/필수slot/runtime·actual human 수용이 남아 Step4와6/7은유지한다. [검수 기록](../event-v3-acceptance-20261028/review.md).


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
