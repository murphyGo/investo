# Execution Plan: Investo

**Date**: 2026-04-26
**Project Type**: Greenfield (1인 개발/운영, Python + GitHub Actions 파이프라인)

---

## Detailed Analysis Summary

### Change Impact Assessment
- **User-facing changes**: Yes — 신규 GitHub Pages 사이트 + 공개 텔레그램 채널 (Public Reader 노출)
- **Structural changes**: Yes — 시스템 자체가 신규 (greenfield)
- **Data model changes**: 없음 (외부 DB 없음). 내부 데이터 모델은 신규 정의 필요
- **API changes**: 외부 API 없음 (도구 자체가 입력=cron 출력=정적 사이트/텔레그램). 내부적으로 데이터 소스 plugin 인터페이스 신규 필요
- **NFR impact**: 다수 — 비용 0원(NFR-002), 컴플라이언스 면책(NFR-004), 신뢰성/graceful degradation(NFR-003), 확장성/plugin(NFR-005), 성능 ≤10분(NFR-001)

### Risk Assessment
- **Risk Level**: **Low** — 1인 운영, 외부 의존성은 모두 무료·교체 가능, 실패해도 비즈니스 영향 없음(개인 도구)
- **Rollback Complexity**: Easy — git revert + 정적 사이트 재배포로 즉시 복구
- **Testing Complexity**: Moderate — 외부 API 다수 + LLM 호출이라 mock/replay fixture 필요

### Component Sketch (preliminary — Application Design에서 확정)
- **Source Adapters** (plugin): 데이터 소스별 fetcher (뉴스, 시세, 거시, 캘린더 등) — US-001, US-008
- **Briefing Generator**: 수집 데이터 → Claude Code CLI → 7섹션 markdown — US-002, US-009
- **Publisher**: markdown 저장 + MkDocs 빌드 + git commit + Pages 배포 — US-003, US-006
- **Notifier**: 텔레그램 채널/Operator chat 디스패치 — US-004, US-007
- **Orchestrator / Workflow**: GitHub Actions YAML + Python entrypoint — US-005

대략 5개 컴포넌트. Plugin 확장은 Source Adapters 한 곳에 집중.

---

## Workflow Visualization

```mermaid
flowchart TD
    Start(["User Request"])

    subgraph INCEPTION["🔵 INCEPTION PHASE"]
        WD["Workspace Detection<br/><b>COMPLETED</b>"]
        RA["Requirements Analysis<br/><b>COMPLETED</b>"]
        US["User Stories<br/><b>COMPLETED</b>"]
        WP["Workflow Planning<br/><b>COMPLETED</b>"]
        AD["Application Design<br/><b>EXECUTE</b>"]
        UG["Units Generation<br/><b>EXECUTE</b>"]
    end

    subgraph CONSTRUCTION["🟢 CONSTRUCTION PHASE"]
        FD["Functional Design<br/>(per-unit, selective)<br/><b>EXECUTE</b>"]
        NFRA["NFR Requirements<br/><b>EXECUTE</b>"]
        NFRD["NFR Design<br/><b>SKIP</b>"]
        ID["Infrastructure Design<br/><b>SKIP</b>"]
        CG["Code Generation<br/><b>EXECUTE</b>"]
        BT["Build and Test<br/><b>EXECUTE</b>"]
    end

    subgraph OPERATIONS["🟡 OPERATIONS PHASE"]
        OPS["Operations<br/><b>PLACEHOLDER</b>"]
    end

    Start --> WD
    WD --> RA
    RA --> US
    US --> WP
    WP --> AD
    AD --> UG
    UG --> FD
    FD --> NFRA
    NFRA --> NFRD
    NFRD --> ID
    ID --> CG
    CG --> BT
    BT --> OPS
    OPS --> End(["Complete"])

    style WD fill:#4CAF50,stroke:#1B5E20,stroke-width:3px,color:#fff
    style RA fill:#4CAF50,stroke:#1B5E20,stroke-width:3px,color:#fff
    style US fill:#4CAF50,stroke:#1B5E20,stroke-width:3px,color:#fff
    style WP fill:#4CAF50,stroke:#1B5E20,stroke-width:3px,color:#fff
    style AD fill:#FFA726,stroke:#E65100,stroke-width:3px,stroke-dasharray: 5 5,color:#000
    style UG fill:#FFA726,stroke:#E65100,stroke-width:3px,stroke-dasharray: 5 5,color:#000
    style FD fill:#FFA726,stroke:#E65100,stroke-width:3px,stroke-dasharray: 5 5,color:#000
    style NFRA fill:#FFA726,stroke:#E65100,stroke-width:3px,stroke-dasharray: 5 5,color:#000
    style NFRD fill:#BDBDBD,stroke:#424242,stroke-width:2px,stroke-dasharray: 5 5,color:#000
    style ID fill:#BDBDBD,stroke:#424242,stroke-width:2px,stroke-dasharray: 5 5,color:#000
    style CG fill:#4CAF50,stroke:#1B5E20,stroke-width:3px,color:#fff
    style BT fill:#4CAF50,stroke:#1B5E20,stroke-width:3px,color:#fff
    style OPS fill:#FFF59D,stroke:#F57F17,stroke-width:2px,color:#000
    style Start fill:#CE93D8,stroke:#6A1B9A,stroke-width:3px,color:#000
    style End fill:#CE93D8,stroke:#6A1B9A,stroke-width:3px,color:#000

    linkStyle default stroke:#333,stroke-width:2px
```

---

## Phases to Execute

### 🔵 INCEPTION PHASE

- [x] Workspace Detection — COMPLETED
- [x] Reverse Engineering — SKIPPED (Greenfield)
- [x] Requirements Analysis — COMPLETED
- [x] User Stories — COMPLETED (9 stories, 2 personas)
- [x] Workflow Planning — IN PROGRESS (this document)
- [ ] **Application Design — EXECUTE**
  - **Rationale**: 5개 컴포넌트(Source Adapters / Briefing Generator / Publisher / Notifier / Orchestrator)와 plugin 인터페이스(US-008) 정의가 필요. 컴포넌트 의존성 그래프가 명확해야 /dev 단계에서 작업 단위 충돌이 없음.
- [ ] **Units Generation — EXECUTE**
  - **Rationale**: 솔로 개발이지만 incremental delivery에 도움. 컴포넌트별 unit으로 쪼개면 (1) 단위별 테스트 가능, (2) PR 단위 명확, (3) 데이터 수집 unit만 먼저 검증 가능 등 장점. 4~5개 단위 예상이라 과부담 없음.

### 🟢 CONSTRUCTION PHASE

- [ ] **Functional Design — EXECUTE (selective per-unit)**
  - **Rationale**: Briefing Generator unit은 LLM 프롬프트 계약, 면책조항 강제 삽입, retry 정책 등 비자명한 비즈니스 로직 보유. Source Adapters는 plugin 인터페이스 정의 필요. Publisher/Notifier 같이 단순한 unit은 design을 건너뛰고 바로 코드로.
- [ ] **NFR Requirements — EXECUTE**
  - **Rationale**: NFR-001(≤10분), NFR-002(비용 0), NFR-003(graceful degradation), NFR-004(면책), NFR-005(plugin) 모두 구체적 수용 기준 정의 필요. 향후 회귀 방지에 필수.
- [ ] **NFR Design — SKIP**
  - **Rationale**: 프로젝트 규모상 NFR Requirements가 이미 design 수준의 구체성 보유. 별도 design 산출물은 중복.
- [ ] **Infrastructure Design — SKIP**
  - **Rationale**: 인프라가 GitHub Actions YAML + GitHub Pages 설정 + GitHub Secrets로 매우 단순. 코드(YAML) 자체가 design. 별도 design 문서는 over-engineering.
- [ ] **Code Generation — EXECUTE (ALWAYS)**
  - **Rationale**: 실제 구현 산출물 필요.
- [ ] **Build and Test — EXECUTE (ALWAYS)**
  - **Rationale**: lint/type/unit/PBT 부분 적용 검증 필요.

### 🟡 OPERATIONS PHASE
- [ ] **Operations — PLACEHOLDER**
  - **Rationale**: 향후 모니터링/배포 워크플로우. 현재는 GitHub Actions 자체가 운영이라 별도 단계 불필요.

---

## Per-Unit Construction Strategy (Preview)

Application Design + Units Generation 후 확정되겠지만 현재 가정:

| Unit (가칭) | Functional Design | NFR Requirements | Notes |
|------------|-------------------|------------------|-------|
| u1: Source Adapters | EXECUTE (plugin interface) | EXECUTE (rate-limit, timeout) | US-001, US-008 |
| u2: Briefing Generator | EXECUTE (LLM contract, prompt) | EXECUTE (NFR-002 cost, NFR-004 disclaimer) | US-002, US-009 |
| u3: Publisher | SKIP (단순 markdown write + mkdocs) | EXECUTE (NFR-001 perf) | US-003, US-006 |
| u4: Notifier | SKIP (HTTP call wrapping) | EXECUTE (NFR-003 발송 실패 격리) | US-004, US-007 |
| u5: Orchestrator | SKIP (entrypoint + workflow YAML) | EXECUTE (NFR-001 ≤10분 전체) | US-005 |

(이 표는 Application Design / Units Generation 후 정식화)

---

## Estimated Timeline

- **Total Phases (Inception 잔여 + Construction)**: 7개 (AD, UG, FD, NFRA, CG, BT, + ops placeholder)
- **Estimated Duration**: 솔로 개발 기준 1~2주 (Inception 잔여 1~2일, Construction 1~2주)

## Success Criteria

- **Primary Goal**: 매일 KST 평일 07:00 / 토요일 09:00에 한국어 시황이 GitHub Pages + Telegram 채널로 자동 게시
- **Key Deliverables**:
  - Python 패키지 (Source Adapters + Briefing Generator + Publisher + Notifier + Orchestrator)
  - GitHub Actions cron workflow
  - MkDocs 사이트 + GitHub Pages 배포
  - 면책조항 자동 삽입된 시황 markdown (archive/YYYY/MM/YYYY-MM-DD.md)
- **Quality Gates**:
  - lint(ruff) + type(mypy strict) + test(pytest, hypothesis partial) 통과
  - 첫 cron 실행에서 에러 없이 시황 게시
  - 면책조항 누락 시 게시 차단 (자동 검증)
  - 단일 소스 실패가 전체를 죽이지 않음 (의도적 실패 주입 테스트)

---

## Extension Compliance Summary

### u155 stage override — 2026-09-09

This bounded extension adds provider selection and rotating ChatGPT credentials
in private automation. It supersedes the original global infrastructure-skip
decision for u155 only.

| Stage | Decision | Reason |
|---|---|---|
| Functional Design | REQUIRED; APPROVED 2026-09-09 | user “진행시켜”; provider choice, session state, persistence-before-publication |
| NFR Requirements | REQUIRED; APPROVED 2026-09-09 | N155-01–16; secret lifecycle, isolation, budgets, failure and cost |
| NFR Design | SKIP separate stage | focused NFR contracts mapped in runtime/Infrastructure design |
| Infrastructure Design | REQUIRED; APPROVED 2026-09-09 | approved single Environment/job, private execution/public output, scoped tokens and schedule ownership |
| Code Generation | REQUIRED; local Steps 1–7 COMPLETE | shared provider boundary, private manual workflow and regression coverage |
| Build/Test + review/cross-check | COMPLETE locally | 5,026 tests; Ruff/format, mypy, actionlint, lock/guards and independent review/cross-check PASS; operational Steps 8/9 remain |

Existing Partial PBT scope and declined Security Baseline extension stay as
recorded. New explicit u155 security requirements are still binding.
No next-unit or activation approval is inferred from this stage registration.

### Existing extension choices

| Extension | Status | Applicable Stages | Compliance Action |
|-----------|--------|-------------------|-------------------|
| Security Baseline | DECLINED | (n/a) | 별도 강제 없음. Secrets는 GitHub Secrets로 관리(NFR-007 baseline) |
| Property-Based Testing | PARTIAL | Code Generation, Build and Test | 순수 함수(데이터 정규화, 섹터 분류, 포맷 변환) + 직렬화 round-trip 한정 hypothesis 적용 |


## u157–u162 selective stages (2026-09-26 planning amendment)

The user approved the six designs on 2026-09-27 and authorized sequential development with a commit/push after each completed unit. Active production rollout and source endpoint qualification retain their explicit evidence gates.

| Unit | Functional Design | NFR Requirements | Separate NFR/Infrastructure Design | Implementation prerequisite |
|---|---|---|---|---|
| u157 | Required; approved 2026-09-27 | Required; shared focused NF1/2/3/6/7/9/10 | Reuse existing platform; shared contracts specify runtime | u157 code complete; first unit commit/push |
| u158 | Required; approved 2026-09-27 | Required; shared focused NF1/2/3/7/9/10 | No new platform | u157 |
| u159 | Required; approved 2026-09-27 | Required; shared focused NF1/3/6/7/9/10 | No new platform | u157/u158 |
| u160 | Required; approved 2026-09-27 | Required; NF3/5/6/7/9/10 | Focused storage/transaction rules in design; no new platform | u157 receipt for cursor integration; window/adapters parallel |
| u161 | Required; approved 2026-09-27 | Required; NF1/4/6/7/8/10 + NFR-008 | Focused network/rights rules in design | Qualification independent; runtime u157; body endpoint gate |
| u162 | Required; approved 2026-09-27 | Skip separate stage; reuse NF6/7/9/10 | No new I/O | u157/u158/u152 |

Normative overview: `aidlc-docs/construction/news-event-briefing/README.md`.
Code delivery, source qualification and public activation each need their own evidence; none is complete in this docs-only planning amendment.

## u154 news-first preamble extension (2026-10-10)

The user's numeric-table reduction instruction authorizes extending existing u154
and completing implementation with the session's per-unit commit/push workflow.
Functional Design is completed in u154/functional-design. Separate NFR
Requirements/Design and Infrastructure stages reuse NFR-003/004/005/006/R13:
pure deterministic assembly, no new I/O, dependency, provider or notification
policy. Code Generation, full Build and Test, independent review and scoped
cross-check are required. Current configured Markdown HTML is tested; viewport
pixel acceptance and event human/scheduled observations are not inferred.

## u180–u183 — Public Insights (2026-10-12)

| Unit | Functional Design | NFR Requirements | NFR Design | Infrastructure Design | Code Generation |
| --- | --- | --- | --- | --- | --- |
| u180 | Required, adopted | Required, adopted | Focused C3–C7 adopted/implemented | Focused existing private job/Pages template validated; activation pending | Local verified7/8, ops Step8 pending |
| u181 | Required, adopted | Required, adopted | Shared + NF181 implemented | Reuseu180; activation pending | Local verified7/8; ops Step8 pending |
| u182 | Adopted 2026-10-25 | Adopted focused NF182 | Reuse shared + unitNF182 | Reuseu180; separate skip | Local verified6/7; Step7 operations pending |
| u183 | Adopted 2026-10-25 | Adopted focused NF183 | Reuse shared + unitNF183 | Reuseu180; separate skip | Local verified7/8; Step8 operations pending |

Initial instruction authorized design. Subsequent user instruction “유닛 하나씩 진행시켜” adopted u180 FD/NFR/Infrastructure for local implementation; Steps1–7 validated, operational Step8 pending. u181/u182 were adopted by subsequent continuation and are locally verified7/8 and6/7; their operating steps remain pending. u183 was subsequently adopted and locally verified7/8; operational activation remains pending. Implementation orderu180→u181→u182→u183; existingunits/gatesstayunchanged. Newfeaturesdefaultoffandshadowwrite0. Codevalidation,sourcepermissions,privatepin/Pages,and5scheduledobservationsareseparateevidence. [Program](../../construction/public-insights-20261012/README.md).

## u187 — Public Insights calendar and chart UI (2026-10-26)

User requested a month calendar and graphs with meaningful axes/scales, then authorized implementation with “gogo”. Focused Functional/NFR design is adopted in [u187 design](../../construction/u187-public-insights-calendar-and-chart-ui/design.md); it covers mixed date precision, numeric/time geometry, accessibility, dependency integrity and failure/resource handling. Reuse existing Pages/private runtime and receipt/publication contract; no separate infrastructure change. Code generation, independent review, local browser validation and exact release CI are required. Source qualification and u180–u183 scheduled acceptance stay separate. Concurrent main registered u184–u186 first; the UI unit uses u187.

## 2026-10-30 — u188–u190 additional macro sources

Source additions approved in TGA→GSCPI→OFR order. Functional Design and NFR Requirements required and completed in `construction/macro-sources-20261030/`; dedicated infrastructure/NFR-design stages reuse existing shared retry/registry/aggregator/publication contracts. Code Generation and local Build & Test complete (per-unit plans5/5). Release and first scheduled execution are separate; previous units and runtime acceptance states unchanged.

### u201 · 시황 총괄 편집 (2026-12-02)

기능·비기능 설계 → 기존 v3 경로의 선정·집필·독립 검토 정책 → 비공개 동일 입력 비교 → 원본 호환·독립 검수. 모델·사람 품질 수용 및 시장별 출시 결정은 u172로 연결한다. [유닛 설계](../../construction/u201-chief-editor/design-brief.md) · [코드 생성 계획](../../construction/plans/u201-chief-editor-code-generation-plan.md)
