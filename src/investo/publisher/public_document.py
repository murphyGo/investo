"""Typed public-document lifecycle and sealed output contracts.

This module is the canonical publisher boundary introduced by u144.  It owns
only immutable in-process values and pure construction checks in this slice;
the phase algorithms and production switch land in later construction steps.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from hashlib import sha256
from itertools import pairwise
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Final, Literal, Self, TypedDict, TypeVar
from unicodedata import name as unicode_name

from investo._internal.briefing_extract import (
    CONCLUSION_PREFIX,
    FALLBACK_BY_PREFIX,
    extract_conclusion,
    extract_watchlist_impact,
)
from investo._internal.daily_thesis_decision import (
    redecide_daily_thesis_for_active_segments,
)
from investo._internal.data_limited_segment import build_data_limited_briefing
from investo._internal.disclaimer import ensure_canonical_disclaimer
from investo._internal.numeric_verify import verify_core_facts
from investo._internal.public_quality_language import (
    PUBLIC_CHANNEL_ANCHOR_LIMITED_TEXT,
    PUBLIC_DAILY_THESIS_LIMITED_TEXT,
    PUBLIC_INDICATOR_LIMITED_TEXT,
    PUBLIC_SHARED_MACRO_LIMITED_TEXT,
    PUBLIC_WATCHPOINT_LIMITED_TEXT,
    first_forbidden_public_evidence,
)
from investo._internal.public_summary_extract import clean_public_summary_text
from investo._internal.public_watermark import replace_timestamp_watermark_line
from investo._internal.source_outcomes import segment_source_outcomes
from investo._internal.summary_quality import (
    SummaryQualityError,
    is_unsafe_summary_value,
    repair_first_viewport_summary,
    validate_first_viewport_summary,
)
from investo._internal.surface_quality import (
    SurfaceQualityIssue,
    find_surface_quality_issues,
    repair_surface_artifacts,
    repair_surface_link_targets,
)
from investo.models.briefing import Briefing
from investo.models.bundle_context import BundleContext
from investo.models.coverage import SourceOutcome, SourceWindowCoverage
from investo.models.event_document import (
    EventEditionDraft,
    EventVisualInput,
    NumericFollowUpEntry,
    PublicEditionView,
)
from investo.models.event_identity import CanonicalEventReceipt
from investo.models.event_narratives import EventGenerationPayload
from investo.models.event_story import StoryPublicationDelta, StoryRecord
from investo.models.events import CompanionOutcome, EventIdentityReceipt, EventWatchpoint
from investo.models.facts import VerifiedFactBundle
from investo.models.items import NormalizedItem
from investo.models.market_anchor import MarketAnchor
from investo.models.news_window import NewsWindowConsumption, NewsWindowPlan
from investo.models.public_artifact import PublicArtifactKind, StagedArtifact
from investo.models.public_document_outcome import (
    NumericContainmentOutcome,
    SegmentFinalizationOutcome,
)
from investo.models.public_document_outcome import (
    SegmentFinalizationState as SegmentFinalizationState,
)
from investo.models.public_notification import (
    EventNotificationSummaryV3,
    PublicEventSummary,
    PublicNotificationSummary,
    TerminalNotificationSummary,
)
from investo.models.segments import (
    CRYPTO,
    DOMESTIC_EQUITY,
    SEGMENT_LABELS,
    US_EQUITY,
    CoverageReasonCode,
    MarketSegment,
    SegmentCoverage,
)
from investo.publisher._public_document_policy import (
    FINALIZATION_DISPOSITION_PRECEDENCE,
    PUBLIC_BLOCK_KINDS,
    FinalizationIssueDisposition,
    PublicBlockKind,
    surface_issue_disposition,
)
from investo.publisher.anchor_assertion_gate import (
    AnchorAssertionFinding,
    NumericAnchorReconciliationError,
    scan_anchor_assertions,
)
from investo.publisher.channel_anchor_block import render_channel_anchor_block
from investo.publisher.compliance_language import (
    ComplianceLanguageError,
    ComplianceReport,
    scan_compliance,
)
from investo.publisher.daily_thesis import (
    assert_distinct_daily_thesis_lines,
    render_daily_thesis_line,
)
from investo.publisher.entity_fact_guard import EntityFactViolation, scan_entity_fact_claims
from investo.publisher.errors import DailyThesisConsistencyError, SurfaceQualityError
from investo.publisher.event_blocks import (
    event_empty_message,
    event_hard_issue_codes,
    event_plain_text,
    reconcile_event_blocks,
    reconcile_event_summaries,
    terminal_events,
)
from investo.publisher.event_watchpoints import (
    build_event_watchpoints,
    event_watchpoint_ids,
    event_watchpoint_issue_codes,
    render_event_watchpoint,
)
from investo.publisher.evidence_accounting import count_rendered_evidence, render_body_used_count
from investo.publisher.news_window import news_observation_matches, render_news_observation
from investo.publisher.numeric_containment import (
    apply_numeric_containment_plan,
    plan_numeric_containment,
)
from investo.publisher.reader_format import (
    SNIPPET_MAX_CHARS,
    bound_first_viewport_snippets,
    bound_first_viewport_summary_lines,
    bound_summary_snippet,
    emit_first_viewport_disclaimer,
    normalize_meaning_region_body,
    project_public_markdown,
    wrap_numbers_bold,
)
from investo.publisher.reader_format.preamble import (
    MARKET_DATA_CLOSE,
    MARKET_DATA_OPEN,
    compose_canonical_preamble,
    preamble_issue_codes,
    unwrap_market_data,
)
from investo.publisher.reader_format.tldr import tldr_fallback_items
from investo.publisher.segment_reader_format import apply_reader_format_to_segments
from investo.publisher.verifier import (
    verify_disclaimer,
    verify_event_disclaimer_footer,
    verify_short_disclaimer_first_viewport,
)
from investo.publisher.watchpoint_matrix import (
    NumericWatchpointBaseline,
    WatchpointComposition,
    WatchpointRenderResult,
    compose_event_watchpoints,
    watchpoint_content_span,
)

PublicDocumentPhase = Literal["generated", "assembled", "projected", "repaired", "validated"]
PublicBlockDisposition = Literal["kept", "repaired", "replaced", "omitted"]
PublicProjectionPolicy = Literal[
    "reader_visible",
    "protected_diagnostics",
    "exact_disclaimer",
]
PublicRegionRequirement = Literal["always", "conditional", "optional"]
PublicSupplementKind = PublicArtifactKind
SegmentInputAbsence = Literal["generation_failed"]
PublicLimitationReason = Literal[
    "limited_coverage",
    "core_price_missing",
    "source_count_unavailable",
    "watchpoint_unavailable",
]
PublicNotificationSummaryIssueCode = Literal[
    "summary.missing_conclusion",
    "summary.invalid_conclusion",
    "summary.invalid_coverage_label",
    "summary.invalid_watchlist",
    "summary.event_mismatch",
]

_PHASES: Final[tuple[PublicDocumentPhase, ...]] = (
    "generated",
    "assembled",
    "projected",
    "repaired",
    "validated",
)
_CANONICAL_SEGMENT_ORDER: Final[tuple[MarketSegment, ...]] = (
    DOMESTIC_EQUITY,
    US_EQUITY,
    CRYPTO,
)
_SUPPLEMENT_KINDS: Final[frozenset[str]] = frozenset({"visual", "chart", "carryover"})
_SURFACE_LINK_ISSUE_CODES: Final[frozenset[str]] = frozenset(
    {"markdown.href_ellipsis", "markdown.unmatched_link"}
)
_RESIDUAL_ACTIONABLE_LINK_DISPOSITIONS: Final[frozenset[FinalizationIssueDisposition]] = frozenset(
    {"repair", "replace_block", "omit_optional_block"}
)
_MUTATING_SURFACE_DISPOSITIONS: Final[frozenset[FinalizationIssueDisposition]] = frozenset(
    {"repair", "replace_block", "omit_optional_block"}
)
_SEGMENTS: Final[frozenset[str]] = frozenset(_CANONICAL_SEGMENT_ORDER)
_PROJECTION_POLICIES: Final[frozenset[str]] = frozenset(
    {"reader_visible", "protected_diagnostics", "exact_disclaimer"}
)
_REGION_REQUIREMENTS: Final[frozenset[str]] = frozenset({"always", "conditional", "optional"})
_BLOCK_DISPOSITIONS: Final[frozenset[str]] = frozenset({"kept", "repaired", "replaced", "omitted"})
_FINALIZATION_TO_BLOCK_DISPOSITION: Final[
    Mapping[FinalizationIssueDisposition, PublicBlockDisposition]
] = MappingProxyType(
    {
        "record_warning": "kept",
        "repair": "repaired",
        "replace_block": "replaced",
        "omit_optional_block": "omitted",
    }
)
_LIMITATION_REASONS: Final[frozenset[str]] = frozenset(
    {
        "limited_coverage",
        "core_price_missing",
        "source_count_unavailable",
        "watchpoint_unavailable",
    }
)
_COVERAGE_REASON_LIMITATIONS: Final[
    Mapping[CoverageReasonCode, tuple[PublicLimitationReason, ...]]
] = MappingProxyType(
    {
        "ZERO_ITEMS": ("limited_coverage",),
        "BELOW_THRESHOLD": ("limited_coverage",),
        "MISSING_NEWS": ("limited_coverage",),
        "MISSING_PRICE": ("core_price_missing",),
        "MISSING_MACRO": ("limited_coverage",),
        "MISSING_CALENDAR": ("limited_coverage",),
        "MISSING_EARNINGS": ("limited_coverage",),
        "SOURCE_FAILED": ("limited_coverage",),
        "SOURCE_SKIPPED": ("limited_coverage",),
        "SOURCE_ZERO": ("limited_coverage",),
        "DOMESTIC_DISCLOSURE_QUIET": (),
        "LOOKAHEAD_DATA_MISSING": ("limited_coverage",),
        "CORE_FAILED": ("core_price_missing",),
        "CORE_SKIPPED": ("core_price_missing",),
        "CORE_ZERO": ("core_price_missing",),
        "CORE_STALE": ("core_price_missing",),
        "ALL_FAILED": ("limited_coverage",),
        "MACRO_ACTUAL_MISSING": ("limited_coverage",),
        "MACRO_ACTUAL_ZERO": ("limited_coverage",),
        "MACRO_ACTUAL_FAILED": ("limited_coverage",),
        "MACRO_ACTUAL_STALE": ("limited_coverage",),
        "MACRO_REQUIRED_OMITTED": ("limited_coverage",),
        "MACRO_FORECAST_UNVERIFIED": ("limited_coverage",),
    }
)
_COVERAGE_LIMITATION_ORDER: Final[tuple[PublicLimitationReason, ...]] = (
    "limited_coverage",
    "core_price_missing",
    "source_count_unavailable",
)
_NOTIFICATION_SUMMARY_ISSUE_CODES: Final[frozenset[str]] = frozenset(
    {
        "summary.missing_conclusion",
        "summary.invalid_conclusion",
        "summary.invalid_coverage_label",
        "summary.invalid_watchlist",
        "summary.event_mismatch",
    }
)
_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_ISSUE_CODE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_MARKER_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^<!-- investo:block (chart|visual|carryover):([a-z0-9][a-z0-9._-]{0,127}) -->$"
)
_MARKER_CLOSE_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^<!-- /investo:block (chart|visual|carryover):([a-z0-9][a-z0-9._-]{0,127}) -->$"
)
_EVENT_IDENTITY_LINE_RE: Final[re.Pattern[str]] = re.compile(
    r"^<!-- (/?)investo:block event:([0-9a-f]{24}) -->$"
)
_SECTION_HEADINGS: Final[tuple[str, ...]] = (
    "## ① 요약",
    "## ② 전일 핵심 이슈",
    "## ③ 섹터/수급 동향",
    "## ④ 지표·이벤트",
    "## ⑤ 주요 종목",
)
_WATCHPOINT_HEADING: Final[str] = "## ⑥ 오늘의 관전 포인트"
_CANONICAL_DISCLAIMER_HEADING: Final[str] = "## ⑦ 면책조항"
_DIAGNOSTICS_OPEN: Final[str] = "<details><summary>수집/품질 진단</summary>"
_DIAGNOSTICS_OPEN_EXPANDED: Final[str] = "<details open><summary>수집/품질 진단</summary>"
_DIAGNOSTICS_CLOSE: Final[str] = "</details>"
_SHARED_MACRO_HEADING: Final[str] = "## ⓪ 오늘의 매크로"
_CRYPTO_INDICATOR_HEADING: Final[str] = "## ⓪-A 크립토 지표"
_CHANNEL_ANCHOR_HEADING: Final[str] = "## ⓪-B 채널 기준선"
_CAUSE_PREFIX: Final[str] = "> **크로스마켓 연결 고리**:"
_THESIS_PREFIX: Final[str] = "> **오늘의 큰 그림:**"
_NAVIGATION_PREFIX: Final[str] = "**세그먼트**:"
_NAVIGATION_LINE_RE: Final[re.Pattern[str]] = re.compile(
    rf"^{re.escape(_NAVIGATION_PREFIX)} .*$",
    re.MULTILINE,
)
_SHORT_DISCLAIMER_EQUITY: Final[str] = "> 정보 제공용 자동 시황이며 매매 권유가 아닙니다."
_SHORT_DISCLAIMER_CRYPTO: Final[str] = (
    "> 정보 제공용 자동 시황이며 가상자산 매매 권유가 아닙니다. "
    "가상자산은 가격 변동성이 매우 큽니다."
)
_EQUITY_ANCHOR_HEADER: Final[str] = "| 종목 | 종가 | 변동 | 비고 |"
_CRYPTO_ANCHOR_HEADER: Final[str] = "| 종목 | 스냅샷(UTC 24h) | 구간 변동 | 비고 |"
_ANCHOR_DELIMITER: Final[str] = "|------|------|------|------|"
_K = TypeVar("_K")
_V = TypeVar("_V")
_surface_logger = logging.getLogger("investo.publisher.segment_reader_format")


def _canonical_active_segments(
    active_segments: Sequence[MarketSegment],
) -> tuple[MarketSegment, ...]:
    active = tuple(active_segments)
    if len(set(active)) != len(active) or any(segment not in _SEGMENTS for segment in active):
        raise ValueError("active_segments must contain unique known segments")
    canonical = tuple(segment for segment in _CANONICAL_SEGMENT_ORDER if segment in active)
    if active != canonical:
        raise ValueError("active_segments must use canonical segment order")
    if not active:
        raise ValueError("active_segments must not be empty")
    return active


def _active_segment_nav_line(
    target_date: date,
    *,
    current_segment: MarketSegment,
    active_segments: Sequence[MarketSegment],
) -> str:
    active = set(_canonical_active_segments(active_segments))
    if current_segment not in active:
        raise ValueError("current_segment must be active")
    filename = f"{target_date.isoformat()}.md"
    parts: list[str] = []
    for segment in _CANONICAL_SEGMENT_ORDER:
        label = SEGMENT_LABELS[segment]
        if segment not in active:
            parts.append(f"{label}(미발행)")
            continue
        href = (
            filename
            if segment == current_segment
            else f"../../../{segment}/{target_date.year}/{target_date.month:02d}/{filename}"
        )
        parts.append(f"[{label}]({href})")
    return f"{_NAVIGATION_PREFIX} {' | '.join(parts)}"


def _assemble_phase_one_presentation_briefings(
    briefings: Mapping[MarketSegment, Briefing],
    *,
    target_date: date,
    active_segments: Sequence[MarketSegment],
) -> dict[MarketSegment, Briefing]:
    """Run nav/disclaimer/summary text producers in phase 1 (pure)."""

    active = _canonical_active_segments(active_segments)
    if set(briefings) != set(active):
        raise ValueError("briefing keys must exactly match active_segments")
    return {
        segment: _assemble_phase_one_presentation_briefing(
            briefings[segment],
            target_date=target_date,
            segment=segment,
            active_segments=active,
        )
        for segment in active
    }


def _assemble_phase_one_presentation_briefing(
    briefing: Briefing,
    *,
    target_date: date,
    segment: MarketSegment,
    active_segments: Sequence[MarketSegment],
) -> Briefing:
    """Run the phase-one presentation producers for one active document."""

    if briefing.target_date != target_date:
        raise ValueError("briefing target_date must match assembly target_date")
    expected_title = f"# {target_date.isoformat()} {SEGMENT_LABELS[segment]} 시황"
    markdown_lines = briefing.rendered_markdown.splitlines(keepends=True)
    if markdown_lines and markdown_lines[0].startswith("# "):
        line_ending = "\n" if markdown_lines[0].endswith("\n") else ""
        markdown_lines[0] = f"{expected_title}{line_ending}"
        markdown = "".join(markdown_lines)
    else:
        markdown = f"{expected_title}\n\n{briefing.rendered_markdown}"
    navigation = _active_segment_nav_line(
        target_date,
        current_segment=segment,
        active_segments=active_segments,
    )
    markdown, navigation_count = _NAVIGATION_LINE_RE.subn(
        navigation,
        markdown,
        count=1,
    )
    if navigation_count == 0:
        title_end = markdown.find("\n")
        if title_end == -1:
            raise ValueError("briefing title line is required for navigation")
        markdown = f"{markdown[: title_end + 1]}\n{navigation}\n{markdown[title_end + 1 :]}"
    markdown = emit_first_viewport_disclaimer(markdown, segment)
    markdown = ensure_canonical_disclaimer(markdown, segment)
    markdown = repair_first_viewport_summary(markdown)
    # u153 / FR-009: bound repair output before evidence accounting/reindex,
    # without rerunning layout transforms or changing caution's old policy.
    markdown = bound_first_viewport_summary_lines(markdown, final_assembly=True)
    markdown = markdown.replace(_DIAGNOSTICS_OPEN_EXPANDED, _DIAGNOSTICS_OPEN)
    return (
        briefing
        if markdown == briefing.rendered_markdown
        else briefing.model_copy(update={"rendered_markdown": markdown})
    )


def _assemble_phase_one_body_evidence(
    briefing: Briefing,
    *,
    segment: MarketSegment,
    source_outcomes: Sequence[SourceOutcome],
    verified_facts: Sequence[object],
) -> Briefing:
    """Render the u123 body-used producer inside phase 1 (pure)."""

    counts = count_rendered_evidence(
        briefing.rendered_markdown,
        segment=segment,
        source_outcomes=tuple(source_outcomes),
        verified_facts=tuple(verified_facts),
    )
    markdown = render_body_used_count(briefing.rendered_markdown, counts)
    return (
        briefing
        if markdown == briefing.rendered_markdown
        else briefing.model_copy(update={"rendered_markdown": markdown})
    )


def _assemble_phase_one_reader_briefings(
    segment_briefings: dict[MarketSegment, Briefing],
    *,
    anchors_by_segment: Mapping[MarketSegment, Sequence[MarketAnchor]],
    bundle_context: BundleContext | None = None,
    items_by_segment: Mapping[MarketSegment, Sequence[NormalizedItem]] | None = None,
    _watchpoint_result_observer: Callable[[MarketSegment, WatchpointRenderResult], None]
    | None = None,
) -> dict[MarketSegment, Briefing]:
    """Run the legacy reader transform as a phase-1 internal collaborator.

    Surface repair remains a text-producing assembly pass. The old transform
    module no longer claims the final compatibility scan; this public-document
    boundary preserves the current fail-close behavior until the typed draft
    terminal validator consumes :func:`_scan_terminal_compliance` directly.
    """

    assembled = apply_reader_format_to_segments(
        segment_briefings,
        anchors_by_segment=anchors_by_segment,
        bundle_context=bundle_context,
        items_by_segment=items_by_segment,
        _surface_repair_observer=_enforce_phase_one_surface_compatibility,
        _watchpoint_result_observer=_watchpoint_result_observer,
    )
    for segment, briefing in assembled.items():
        scan_compliance(briefing.rendered_markdown, segment)
    return assembled


def _enforce_phase_one_surface_compatibility(
    segment: MarketSegment,
    before_repair: str,
    after_repair: str,
) -> None:
    """Keep legacy diagnostics while deferring u150-owned link findings to E3."""

    issues_before = find_surface_quality_issues(before_repair)
    issues_after = find_surface_quality_issues(after_repair)
    for issue in (*issues_before, *issues_after):
        if issue.severity == "warn":
            _surface_logger.warning(
                "surface_quality.%s segment=%s",
                issue.code,
                segment,
                extra={
                    "segment": segment,
                    "code": issue.code,
                    "region": issue.region,
                },
            )
    # When this projected document contains any link defect, E3 must retain the
    # complete owned-region finding set from the same original bytes. Deferring
    # only the link code would let a co-located legacy blocker stop before the
    # terminal containment policy can apply one stable region action.
    has_link_issue = any(issue.code in _SURFACE_LINK_ISSUE_CODES for issue in issues_after)
    has_watermark_issue = any(issue.code == "watermark.window_bracket" for issue in issues_after)
    blocking_issues = (
        ()
        if has_link_issue and not has_watermark_issue
        else tuple(issue for issue in issues_after if issue.severity == "block")
    )
    if blocking_issues:
        raise SurfaceQualityError(segment=segment, issues=blocking_issues)


def _require_identifier(value: str, *, field_name: str) -> None:
    if _ID_RE.fullmatch(value) is None:
        raise ValueError(f"{field_name} must use the bounded public-document identifier syntax")


def _require_unique(values: Sequence[str], *, field_name: str) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"{field_name} must be unique")


def _canonical_issue_codes(issue_codes: Sequence[str]) -> tuple[str, ...]:
    canonical = tuple(sorted(set(issue_codes)))
    if any(_ISSUE_CODE_RE.fullmatch(code) is None for code in canonical):
        raise ValueError("issue_codes must contain bounded machine-readable codes")
    return canonical


def _derive_public_limitation_reasons(
    *,
    coverage: SegmentCoverage,
    source_outcomes: Sequence[SourceOutcome],
) -> tuple[PublicLimitationReason, ...]:
    """Map private typed coverage state to stable reader-projection reasons."""

    derived: set[PublicLimitationReason] = set()
    if coverage.status != "normal":
        derived.add("limited_coverage")
    for reason_code in coverage.reason_codes:
        try:
            derived.update(_COVERAGE_REASON_LIMITATIONS[reason_code])
        except KeyError as exc:
            raise ValueError("coverage contains an unclassified reason code") from exc
    if coverage.source_count == 0 or not source_outcomes:
        derived.add("source_count_unavailable")
    return tuple(reason for reason in _COVERAGE_LIMITATION_ORDER if reason in derived)


def _freeze_mapping(value: Mapping[_K, _V]) -> Mapping[_K, _V]:
    return MappingProxyType(dict(value))


def _snapshot_item(item: NormalizedItem) -> NormalizedItem:
    """Copy the only mutable container inside a frozen NormalizedItem."""

    return item.model_copy(
        deep=False,
        update={"raw_metadata": MappingProxyType(dict(item.raw_metadata))},
    )


def _snapshot_bundle_context(context: BundleContext | None) -> BundleContext | None:
    """Defensively freeze BundleContext's two dict-backed fields."""

    if context is None:
        return None
    decision = context.daily_thesis_decision.model_copy(
        update={
            "per_segment_lines": MappingProxyType(
                dict(context.daily_thesis_decision.per_segment_lines)
            )
        },
    )
    return context.model_copy(
        update={
            "segments": MappingProxyType(dict(context.segments)),
            "daily_thesis_decision": decision,
        },
    )


@dataclass(frozen=True, slots=True)
class PublicDocumentSupplement:
    supplement_id: str
    kind: PublicSupplementKind
    markdown: str
    stable_order: int
    artifact_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_identifier(self.supplement_id, field_name="supplement_id")
        if self.kind not in _SUPPLEMENT_KINDS:
            raise ValueError("kind must be visual, chart, or carryover")
        if not self.markdown.strip():
            raise ValueError("supplement markdown must not be blank")
        if "investo:block" in self.markdown:
            raise ValueError("supplement markdown must not contain investo:block markers")
        if self.stable_order < 0:
            raise ValueError("stable_order must be >= 0")
        artifact_ids = tuple(self.artifact_ids)
        _require_unique(artifact_ids, field_name="supplement artifact_ids")
        for artifact_id in artifact_ids:
            _require_identifier(artifact_id, field_name="artifact_id")
        object.__setattr__(self, "artifact_ids", artifact_ids)


@dataclass(frozen=True, slots=True)
class PublicDocumentContext:
    target_date: date
    expected_segments: tuple[MarketSegment, ...]
    input_absences: Mapping[MarketSegment, SegmentInputAbsence]
    anchors_by_segment: Mapping[MarketSegment, tuple[MarketAnchor, ...]]
    items_by_segment: Mapping[MarketSegment, tuple[NormalizedItem, ...]]
    coverage_by_segment: Mapping[MarketSegment, SegmentCoverage]
    source_outcomes: tuple[SourceOutcome, ...]
    bundle_context: BundleContext | None
    fact_bundle: VerifiedFactBundle
    entity_observed_at_utc: datetime
    active_segments: tuple[MarketSegment, ...] | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    supplements_by_segment: Mapping[MarketSegment, tuple[PublicDocumentSupplement, ...]] = field(
        default_factory=dict
    )
    staged_artifacts_by_segment: Mapping[MarketSegment, tuple[StagedArtifact, ...]] = field(
        default_factory=dict
    )
    event_payloads_by_segment: Mapping[MarketSegment, EventGenerationPayload] = field(
        default_factory=dict
    )
    news_window_plan: NewsWindowPlan | None = None
    news_window_consumptions_by_segment: Mapping[
        MarketSegment, tuple[NewsWindowConsumption, ...]
    ] = field(default_factory=dict)
    news_window_coverage: tuple[SourceWindowCoverage, ...] = ()
    canonical_event_baselines: Mapping[MarketSegment, tuple[CanonicalEventReceipt, ...]] = field(
        default_factory=dict
    )
    canonical_baseline_available: Mapping[MarketSegment, bool] = field(default_factory=dict)
    story_baselines: Mapping[MarketSegment, tuple[StoryRecord, ...]] = field(default_factory=dict)
    event_asset_terms_by_segment: Mapping[MarketSegment, tuple[str, ...]] = field(
        default_factory=dict
    )
    event_visual_inputs_by_segment: Mapping[MarketSegment, tuple[EventVisualInput, ...]] = field(
        default_factory=dict
    )

    def __post_init__(self) -> None:
        expected = tuple(self.expected_segments)
        if not expected:
            raise ValueError("expected_segments must not be empty")
        if len(set(expected)) != len(expected):
            raise ValueError("expected_segments must not contain duplicates")
        canonical_positions = tuple(_CANONICAL_SEGMENT_ORDER.index(segment) for segment in expected)
        if canonical_positions != tuple(sorted(canonical_positions)):
            raise ValueError("expected_segments must follow canonical segment order")
        if self.entity_observed_at_utc.utcoffset() is None:
            raise ValueError("entity_observed_at_utc must be timezone-aware")
        if self.fact_bundle.target_date != self.target_date:
            raise ValueError("fact_bundle target_date must equal context target_date")

        expected_set = set(expected)
        absences = dict(self.input_absences)
        if not set(absences) <= expected_set:
            raise ValueError("input_absences contains an unexpected segment")
        if any(reason != "generation_failed" for reason in absences.values()):
            raise ValueError("input_absences contains an unsupported reason")
        generated = expected_set - set(absences)
        default_active = tuple(segment for segment in expected if segment in generated)
        active = default_active if self.active_segments is None else tuple(self.active_segments)
        if len(set(active)) != len(active) or not set(active) <= generated:
            raise ValueError("active_segments must be unique generated segments")
        if active != tuple(segment for segment in expected if segment in set(active)):
            raise ValueError("active_segments must follow expected segment order")

        anchors = {segment: tuple(values) for segment, values in self.anchors_by_segment.items()}
        items = {
            segment: tuple(_snapshot_item(value) for value in values)
            for segment, values in self.items_by_segment.items()
        }
        coverage = dict(self.coverage_by_segment)
        supplements = {
            segment: tuple(values) for segment, values in self.supplements_by_segment.items()
        }
        artifacts = {
            segment: tuple(values) for segment, values in self.staged_artifacts_by_segment.items()
        }
        event_payloads = dict(self.event_payloads_by_segment)
        news_consumptions = {
            segment: tuple(values)
            for segment, values in self.news_window_consumptions_by_segment.items()
        }
        for field_name, mapping in (
            ("anchors_by_segment", anchors),
            ("items_by_segment", items),
            ("coverage_by_segment", coverage),
            ("supplements_by_segment", supplements),
            ("staged_artifacts_by_segment", artifacts),
            ("event_payloads_by_segment", event_payloads),
            ("news_window_consumptions_by_segment", news_consumptions),
        ):
            if not set(mapping) <= generated:
                raise ValueError(f"{field_name} contains an absent or unexpected segment")
        if set(coverage) != generated:
            raise ValueError(
                "coverage_by_segment must contain every generated segment exactly once"
            )
        if any(value.segment != segment for segment, value in coverage.items()):
            raise ValueError("coverage_by_segment key must match SegmentCoverage.segment")
        if any(not isinstance(value, EventGenerationPayload) for value in event_payloads.values()):
            raise TypeError("event_payloads_by_segment requires immutable EventGenerationPayload")
        for segment, receipts in news_consumptions.items():
            if self.news_window_plan is None:
                raise ValueError("news consumption requires its exact observation plan")
            for receipt in receipts:
                window = self.news_window_plan.windows.get((receipt.source_name, segment))
                if (
                    receipt.segment != segment
                    or receipt.phase != "generated"
                    or window is None
                    or receipt.run_id != self.news_window_plan.run_id
                    or receipt.baseline_ref != self.news_window_plan.baseline_ref
                    or receipt.baseline_cursor_hash != self.news_window_plan.baseline_cursor_hash
                    or receipt.requested_start != window.requested_start
                    or receipt.end_utc != window.end_utc
                ):
                    raise ValueError("news consumption must match its generated window")

        supplement_ids: list[str] = []
        artifact_by_id: dict[str, StagedArtifact] = {}
        public_paths: set[PurePosixPath] = set()
        for segment in expected:
            segment_supplements = supplements.get(segment, ())
            ordering = tuple(
                (value.stable_order, value.kind, value.supplement_id)
                for value in segment_supplements
            )
            if ordering != tuple(sorted(ordering)):
                raise ValueError("supplements must use stable (order, kind, id) ordering")
            order_kind = tuple((value.stable_order, value.kind) for value in segment_supplements)
            if len(set(order_kind)) != len(order_kind):
                raise ValueError("supplements must not duplicate (stable_order, kind)")
            supplement_ids.extend(value.supplement_id for value in segment_supplements)
            for artifact in artifacts.get(segment, ()):
                if artifact.segment != segment:
                    raise ValueError("staged artifact key must match artifact.segment")
                if artifact.artifact_id in artifact_by_id:
                    raise ValueError("artifact_id must be globally unique")
                if artifact.relative_public_path in public_paths:
                    raise ValueError("relative_public_path must be globally unique")
                artifact_by_id[artifact.artifact_id] = artifact
                public_paths.add(artifact.relative_public_path)
        _require_unique(supplement_ids, field_name="supplement_id")

        referenced_ids: list[str] = []
        for segment, segment_supplements in supplements.items():
            for supplement in segment_supplements:
                for artifact_id in supplement.artifact_ids:
                    referenced_artifact = artifact_by_id.get(artifact_id)
                    if referenced_artifact is None:
                        raise ValueError("supplement references an unknown staged artifact")
                    if (
                        referenced_artifact.segment != segment
                        or referenced_artifact.kind != supplement.kind
                    ):
                        raise ValueError("supplement artifact segment/kind must match")
                    referenced_ids.append(artifact_id)
        for segment, visuals in self.event_visual_inputs_by_segment.items():
            if segment not in generated:
                raise ValueError("native visual contains an absent segment")
            for visual in visuals:
                EventVisualInput.model_validate(visual.model_dump())
                for artifact_id in visual.artifact_ids:
                    native_artifact = artifact_by_id.get(artifact_id)
                    if (
                        native_artifact is None
                        or native_artifact.segment != segment
                        or native_artifact.kind != "visual"
                    ):
                        raise ValueError("native visual references an unknown staged artifact")
                    referenced_ids.append(artifact_id)
        _require_unique(referenced_ids, field_name="supplement artifact references")
        if set(referenced_ids) != set(artifact_by_id):
            raise ValueError("every staged artifact must be referenced by one supplement")

        object.__setattr__(self, "expected_segments", expected)
        object.__setattr__(self, "input_absences", _freeze_mapping(absences))
        object.__setattr__(self, "active_segments", active)
        object.__setattr__(self, "anchors_by_segment", _freeze_mapping(anchors))
        object.__setattr__(self, "items_by_segment", _freeze_mapping(items))
        object.__setattr__(self, "coverage_by_segment", _freeze_mapping(coverage))
        object.__setattr__(self, "source_outcomes", tuple(self.source_outcomes))
        object.__setattr__(self, "bundle_context", _snapshot_bundle_context(self.bundle_context))
        object.__setattr__(self, "supplements_by_segment", _freeze_mapping(supplements))
        object.__setattr__(self, "staged_artifacts_by_segment", _freeze_mapping(artifacts))
        object.__setattr__(self, "event_payloads_by_segment", _freeze_mapping(event_payloads))
        object.__setattr__(
            self, "news_window_consumptions_by_segment", _freeze_mapping(news_consumptions)
        )
        object.__setattr__(self, "news_window_coverage", tuple(self.news_window_coverage))
        for name in (
            "canonical_event_baselines",
            "canonical_baseline_available",
            "story_baselines",
            "event_asset_terms_by_segment",
            "event_visual_inputs_by_segment",
        ):
            native_mapping = dict(getattr(self, name))
            if not set(native_mapping) <= generated:
                raise ValueError("native baseline contains an absent segment")
            if name == "canonical_baseline_available":
                if any(type(value) is not bool for value in native_mapping.values()):
                    raise TypeError("native baseline availability requires booleans")
            else:
                native_mapping = {
                    segment: tuple(values) for segment, values in native_mapping.items()
                }
                if name == "event_asset_terms_by_segment" and any(
                    not isinstance(term, str) or not 1 <= len(term) <= 80
                    for terms in native_mapping.values()
                    for term in terms
                ):
                    raise ValueError("native asset selection invalid")
            object.__setattr__(self, name, _freeze_mapping(native_mapping))


@dataclass(frozen=True, slots=True)
class PublicDocumentRegion:
    region_id: str
    block: PublicBlockKind
    required: bool
    projection_policy: PublicProjectionPolicy
    start: int
    end: int
    content_start: int
    content_end: int

    def __post_init__(self) -> None:
        if not self.region_id:
            raise ValueError("region_id must not be empty")
        if self.block not in PUBLIC_BLOCK_KINDS:
            raise ValueError("block must be a known public block kind")
        if self.projection_policy not in _PROJECTION_POLICIES:
            raise ValueError("projection_policy is not supported")
        if not (0 <= self.start <= self.content_start <= self.content_end <= self.end):
            raise ValueError("region offsets must be ordered and non-negative")


@dataclass(frozen=True, slots=True)
class PublicRegionExpectation:
    target_date: date
    segment: MarketSegment
    segmented_mode: bool
    supplement_ids: tuple[str, ...]
    shared_macro_required: bool
    crypto_indicators_required: bool
    channel_anchors_required: bool
    daily_thesis_required: bool
    anchor_table_required: bool
    canonical_preamble_required: bool = False

    def __post_init__(self) -> None:
        if self.segment not in _SEGMENTS:
            raise ValueError("segment must be a known market segment")
        boolean_fields = (
            self.segmented_mode,
            self.shared_macro_required,
            self.crypto_indicators_required,
            self.channel_anchors_required,
            self.daily_thesis_required,
            self.anchor_table_required,
            self.canonical_preamble_required,
        )
        if any(type(value) is not bool for value in boolean_fields):
            raise TypeError("public region expectation flags must be bool")
        if self.crypto_indicators_required and self.segment != CRYPTO:
            raise ValueError("crypto indicators are forbidden on non-crypto segments")
        supplement_ids = tuple(self.supplement_ids)
        _require_unique(supplement_ids, field_name="supplement_ids")
        for supplement_id in supplement_ids:
            _require_identifier(supplement_id, field_name="supplement_id")
        object.__setattr__(self, "supplement_ids", supplement_ids)


@dataclass(frozen=True, slots=True)
class PublicDocumentLayout:
    markdown: str
    regions: tuple[PublicDocumentRegion, ...]
    expectation: PublicRegionExpectation

    def __post_init__(self) -> None:
        if not self.markdown:
            raise ValueError("layout markdown must not be empty")
        regions = tuple(self.regions)
        if tuple(sorted(regions, key=lambda region: (region.start, region.end))) != regions:
            raise ValueError("layout regions must use source order")
        region_ids = tuple(region.region_id for region in regions)
        _require_unique(region_ids, field_name="region_id")
        prior_end = 0
        for region in regions:
            if region.end > len(self.markdown):
                raise ValueError("region offsets exceed markdown length")
            if region.start < prior_end:
                raise ValueError("layout regions must not overlap")
            prior_end = region.end
        object.__setattr__(self, "regions", regions)

    def replace_region_body(
        self,
        region_id: str,
        replacement_body: str,
    ) -> PublicDocumentLayout:
        """Replace one owned body by its indexed offsets, then fully reindex."""

        region = _require_layout_region(self, region_id)
        if not isinstance(replacement_body, str):
            raise TypeError("replacement_body must be str")
        markdown = (
            self.markdown[: region.content_start]
            + replacement_body
            + self.markdown[region.content_end :]
        )
        reindexed = type(self).reindex(markdown, expectation=self.expectation)
        _require_stable_region_ids(
            before=self.regions,
            after=reindexed.regions,
            operation="replacement",
        )
        return reindexed

    def omit_optional_region(self, region_id: str) -> PublicDocumentLayout:
        """Omit one degradable region without weakening structural ownership."""

        region = _require_layout_region(self, region_id)
        if region.block in {"visual", "chart", "carryover"}:
            if region.content_start == region.content_end:
                raise ValueError("marker-backed region is already omitted")
            return self.replace_region_body(region_id, "")
        if region.block != "cause_map" or region.required:
            raise ValueError("region is not an optional omittable block")
        markdown = self.markdown[: region.start] + self.markdown[region.end :]
        reindexed = type(self).reindex(markdown, expectation=self.expectation)
        expected_ids = tuple(
            existing.region_id
            for existing in self.regions
            if existing.region_id != region_id and existing.block != "first_viewport"
        )
        actual_ids = tuple(
            existing.region_id
            for existing in reindexed.regions
            if existing.block != "first_viewport"
        )
        if actual_ids != expected_ids:
            raise ValueError("region IDs changed outside the omitted optional block")
        return reindexed

    @classmethod
    def reindex(
        cls,
        markdown: str,
        *,
        expectation: PublicRegionExpectation,
    ) -> PublicDocumentLayout:
        """Build the exhaustive FD region partition for one active pass."""

        return _reindex_public_document(markdown, expectation=expectation)


@dataclass(frozen=True, slots=True)
class RegionSpec:
    id_pattern: str
    block: PublicBlockKind
    start_rule: str
    end_rule: str
    requirement: PublicRegionRequirement
    projection_policy: PublicProjectionPolicy
    repeatable: bool = False

    def __post_init__(self) -> None:
        if not self.id_pattern or not self.start_rule or not self.end_rule:
            raise ValueError("region spec rules must not be empty")
        if self.block not in PUBLIC_BLOCK_KINDS:
            raise ValueError("block must be a known public block kind")
        if self.requirement not in _REGION_REQUIREMENTS:
            raise ValueError("region requirement is not supported")
        if self.projection_policy not in _PROJECTION_POLICIES:
            raise ValueError("projection_policy is not supported")


_REGION_SPECS: Final[tuple[RegionSpec, ...]] = (
    RegionSpec(
        "disclaimer:canonical",
        "disclaimer",
        f"line exactly {_CANONICAL_DISCLAIMER_HEADING!r}",
        "EOF",
        "always",
        "exact_disclaimer",
    ),
    RegionSpec(
        "diagnostics:quality",
        "diagnostics",
        f"line exactly {_DIAGNOSTICS_OPEN!r}",
        f"matching {_DIAGNOSTICS_CLOSE!r} inclusive",
        "always",
        "protected_diagnostics",
    ),
    RegionSpec(
        "chart:{supplement_id}",
        "chart",
        "exact investo:block chart:{supplement_id} open marker",
        "matching exact close marker inclusive",
        "conditional",
        "reader_visible",
        True,
    ),
    RegionSpec(
        "visual:{supplement_id}",
        "visual",
        "exact investo:block visual:{supplement_id} open marker",
        "matching exact close marker inclusive",
        "conditional",
        "reader_visible",
        True,
    ),
    RegionSpec(
        "carryover:{supplement_id}",
        "carryover",
        "exact investo:block carryover:{supplement_id} open marker",
        "matching exact close marker inclusive",
        "conditional",
        "reader_visible",
        True,
    ),
    RegionSpec(
        "macro:shared",
        "shared_macro",
        f"line exactly {_SHARED_MACRO_HEADING!r}",
        "next H2 or EOF",
        "conditional",
        "reader_visible",
    ),
    RegionSpec(
        "indicator:crypto",
        "crypto_indicators",
        f"line exactly {_CRYPTO_INDICATOR_HEADING!r}",
        "next H2 or EOF",
        "conditional",
        "reader_visible",
    ),
    RegionSpec(
        "anchor:channel",
        "channel_anchors",
        f"line exactly {_CHANNEL_ANCHOR_HEADING!r}",
        "next H2 or EOF",
        "conditional",
        "reader_visible",
    ),
    RegionSpec(
        "cause:cross_market",
        "cause_map",
        f"line prefix {_CAUSE_PREFIX!r}",
        "newline",
        "optional",
        "reader_visible",
    ),
    RegionSpec(
        "thesis:daily",
        "daily_thesis",
        f"line prefix {_THESIS_PREFIX!r}",
        "newline",
        "conditional",
        "reader_visible",
    ),
    RegionSpec(
        "navigation:segments",
        "navigation",
        f"line prefix {_NAVIGATION_PREFIX!r}",
        "newline",
        "conditional",
        "reader_visible",
    ),
    RegionSpec(
        "disclaimer:short",
        "disclaimer",
        "segment-exact short disclaimer line",
        "newline",
        "always",
        "exact_disclaimer",
    ),
    RegionSpec(
        "anchor:market",
        "anchor_table",
        "segment-exact anchor table header line",
        "first non-table line after exact delimiter",
        "conditional",
        "reader_visible",
    ),
    RegionSpec(
        "watchpoints:section[`:continuation:{ordinal}`]",
        "watchpoints",
        f"primary: line exactly {_WATCHPOINT_HEADING!r}; continuation: residual after marker",
        "next marker, diagnostics start, or canonical disclaimer",
        "always",
        "reader_visible",
        True,
    ),
    RegionSpec(
        "section:{n}[`:continuation:{ordinal}`]",
        "section_body",
        "primary: exact canonical section H2; continuation: residual after marker",
        "next marker, numbered H2, or special owned H2",
        "always",
        "reader_visible",
        True,
    ),
    RegionSpec(
        "header:title",
        "header",
        "first line exact target-date segment title",
        "newline",
        "always",
        "reader_visible",
    ),
    RegionSpec(
        "summary:tldr",
        "first_viewport",
        "canonical TLDR H2 when canonical preamble is required",
        "next separately owned preamble block",
        "conditional",
        "reader_visible",
    ),
    RegionSpec(
        "shell:market_data:open",
        "header",
        "exact owned market-data details opener and summary",
        "after fixed summary; no replaceable content",
        "conditional",
        "reader_visible",
    ),
    RegionSpec(
        "shell:market_data:close",
        "header",
        "exact owned market-data closing tag and marker",
        "after fixed marker; no replaceable content",
        "conditional",
        "reader_visible",
    ),
    RegionSpec(
        "first_viewport:{ordinal}",
        "first_viewport",
        "remaining non-empty unclaimed span before section 1",
        "next claimed span or section 1",
        "conditional",
        "reader_visible",
        True,
    ),
)


@dataclass(frozen=True, slots=True)
class _MarkdownLine:
    start: int
    end: int
    content_end: int
    text: str


@dataclass(frozen=True, slots=True)
class _RegionCandidate:
    priority: int
    region: PublicDocumentRegion


class _PublicDocumentLayoutError(ValueError):
    """Typed required-structure failure owned by the survivor fixed point."""

    def __init__(self, issue_code: str) -> None:
        self.issue_code = issue_code
        super().__init__(f"public document layout invalid: {issue_code}")


def _layout_error(issue_code: str) -> _PublicDocumentLayoutError:
    return _PublicDocumentLayoutError(issue_code)


def _markdown_lines(markdown: str) -> tuple[_MarkdownLine, ...]:
    lines: list[_MarkdownLine] = []
    for match in re.finditer(r"[^\r\n]*(?:\r\n|\r|\n|$)", markdown):
        raw = match.group(0)
        if not raw:
            continue
        if raw.endswith("\r\n"):
            content_end = match.end() - 2
        elif raw.endswith(("\r", "\n")):
            content_end = match.end() - 1
        else:
            content_end = match.end()
        lines.append(
            _MarkdownLine(
                start=match.start(),
                end=match.end(),
                content_end=content_end,
                text=markdown[match.start() : content_end],
            )
        )
    return tuple(lines)


def _candidate(
    *,
    priority: int,
    region_id: str,
    block: PublicBlockKind,
    required: bool,
    projection_policy: PublicProjectionPolicy,
    start: int,
    end: int,
    content_start: int,
    content_end: int,
) -> _RegionCandidate:
    return _RegionCandidate(
        priority=priority,
        region=PublicDocumentRegion(
            region_id=region_id,
            block=block,
            required=required,
            projection_policy=projection_policy,
            start=start,
            end=end,
            content_start=content_start,
            content_end=content_end,
        ),
    )


def _matching_line_indices(lines: Sequence[_MarkdownLine], text: str) -> tuple[int, ...]:
    return tuple(index for index, line in enumerate(lines) if line.text == text)


def _prefix_line_indices(lines: Sequence[_MarkdownLine], prefix: str) -> tuple[int, ...]:
    return tuple(index for index, line in enumerate(lines) if line.text.startswith(prefix))


def _one_line_index(
    indices: Sequence[int],
    *,
    region_id: str,
    expected: bool,
) -> int | None:
    if len(indices) > 1:
        raise _layout_error(f"structure.duplicate.{region_id}")
    if expected and not indices:
        raise _layout_error(f"structure.missing.{region_id}")
    if not expected and indices:
        raise _layout_error(f"structure.unexpected.{region_id}")
    return indices[0] if indices else None


def _next_h2_start(
    lines: Sequence[_MarkdownLine],
    *,
    after_index: int,
    markdown_length: int,
) -> int:
    return next(
        (line.start for line in lines[after_index + 1 :] if line.text.startswith("## ")),
        markdown_length,
    )


def _render_supplement_block(supplement: PublicDocumentSupplement) -> str:
    """Wrap one typed E1 supplement in its canonical invisible marker pair."""

    region_id = f"{supplement.kind}:{supplement.supplement_id}"
    body = supplement.markdown
    separator = "" if body.endswith(("\n", "\r")) else "\n"
    return (
        f"<!-- investo:block {region_id} -->\n"
        f"{body}{separator}"
        f"<!-- /investo:block {region_id} -->\n"
    )


def _apply_pre_finalization_supplements(
    briefing: Briefing,
    *,
    supplements: Sequence[PublicDocumentSupplement],
    place: Callable[[str, tuple[str, ...]], str],
    owned_regions: Sequence[tuple[PublicSupplementKind, str]] = (),
) -> Briefing:
    """Apply already-rendered E1 supplements through one mutation boundary.

    Producers retain their existing kind-specific placement algorithm by
    supplying ``place``. This adapter owns canonical marker wrapping and the
    sole ``Briefing.rendered_markdown`` replacement for visual, chart, and
    carryover producers while the complete pure finalizer is wired in.

    An empty supplement tuple still invokes ``place``. Carryover uses that
    branch to remove a stale legacy block when today's typed input is empty.
    """

    ordered = tuple(supplements)
    ordering = tuple(
        (supplement.stable_order, supplement.kind, supplement.supplement_id)
        for supplement in ordered
    )
    if ordering != tuple(sorted(ordering)):
        raise ValueError("supplements must use stable (order, kind, id) ordering")
    _require_unique(
        tuple(supplement.supplement_id for supplement in ordered),
        field_name="supplement_id",
    )
    order_kind = tuple((supplement.stable_order, supplement.kind) for supplement in ordered)
    if len(set(order_kind)) != len(order_kind):
        raise ValueError("supplements must not duplicate (stable_order, kind)")

    rendered = tuple(_render_supplement_block(supplement) for supplement in ordered)
    rendered_by_region = {
        (supplement.kind, supplement.supplement_id): block
        for supplement, block in zip(ordered, rendered, strict=True)
    }
    region_order = tuple(dict.fromkeys((*rendered_by_region, *owned_regions)))
    for kind, supplement_id in region_order:
        if kind not in _SUPPLEMENT_KINDS:
            raise ValueError("owned supplement kind must be visual, chart, or carryover")
        _require_identifier(supplement_id, field_name="owned supplement_id")

    markdown = briefing.rendered_markdown
    for kind, supplement_id in region_order:
        _validate_existing_supplement_region(
            markdown,
            kind=kind,
            supplement_id=supplement_id,
        )
    if (
        rendered
        and all(block in markdown for block in rendered)
        and len(region_order) == len(rendered_by_region)
    ):
        return briefing
    placement_input = markdown
    for region in region_order:
        expected = rendered_by_region.get(region)
        if expected is not None and expected in placement_input:
            continue
        placement_input = _remove_existing_supplement_region(
            placement_input,
            kind=region[0],
            supplement_id=region[1],
        )
    placed = place(placement_input, rendered)
    return (
        briefing
        if placed == markdown
        else briefing.model_copy(update={"rendered_markdown": placed})
    )


def _remove_existing_supplement_region(
    markdown: str,
    *,
    kind: PublicSupplementKind,
    supplement_id: str,
) -> str:
    """Remove one complete typed marker pair before replacement/omission."""

    pattern = _validate_existing_supplement_region(
        markdown,
        kind=kind,
        supplement_id=supplement_id,
    )
    if pattern is None:
        return markdown
    return pattern.sub("", markdown, count=1)


def _validate_existing_supplement_region(
    markdown: str,
    *,
    kind: PublicSupplementKind,
    supplement_id: str,
) -> re.Pattern[str] | None:
    """Return the unique balanced marker pattern or fail closed."""

    region_id = f"{kind}:{supplement_id}"
    opening = f"<!-- investo:block {region_id} -->"
    closing = f"<!-- /investo:block {region_id} -->"
    opening_count = len(re.findall(rf"^{re.escape(opening)}$", markdown, re.MULTILINE))
    closing_count = len(re.findall(rf"^{re.escape(closing)}$", markdown, re.MULTILINE))
    if opening_count == closing_count == 0:
        return None
    if opening_count != 1 or closing_count != 1:
        raise ValueError("existing supplement marker must be one balanced pair")
    pattern = re.compile(
        rf"^{re.escape(opening)}(?:\r?\n|\r).*?^{re.escape(closing)}(?:\r?\n|\r)?",
        re.MULTILINE | re.DOTALL,
    )
    matches = tuple(pattern.finditer(markdown))
    if len(matches) != 1:
        raise ValueError("existing supplement marker must be one balanced pair")
    return pattern


def _marker_candidates(
    markdown: str,
    *,
    lines: Sequence[_MarkdownLine],
    expectation: PublicRegionExpectation,
) -> tuple[_RegionCandidate, ...]:
    open_marker: tuple[int, str, str] | None = None
    candidates: list[_RegionCandidate] = []
    supplement_ids: list[str] = []
    open_event: str | None = None
    event_ids: set[str] = set()
    event_section_start = markdown.find("## ② 전일 핵심 이슈")
    event_section_end = markdown.find("\n## ③ 섹터/수급 동향", event_section_start)
    priorities = {"chart": 3, "visual": 4, "carryover": 5}
    for index, line in enumerate(lines):
        if "investo:block" not in line.text:
            continue
        event_marker = _EVENT_IDENTITY_LINE_RE.fullmatch(line.text)
        if event_marker is not None:
            # Event markers identify children of section ②. They never own a
            # second mutable region or enter the supplement artifact registry.
            if not event_section_start <= line.start < event_section_end or open_marker is not None:
                raise _layout_error("structure.event_marker_scope")
            event_id = event_marker.group(2)
            if not event_marker.group(1):
                if open_event is not None or event_id in event_ids:
                    raise _layout_error("structure.event_marker_identity")
                open_event = event_id
                event_ids.add(event_id)
            else:
                if open_event != event_id:
                    raise _layout_error("structure.event_marker_identity")
                open_event = None
            continue
        if open_event is not None:
            raise _layout_error("structure.event_marker_scope")
        opening = _MARKER_LINE_RE.fullmatch(line.text)
        closing = _MARKER_CLOSE_LINE_RE.fullmatch(line.text)
        if opening is not None:
            if open_marker is not None:
                raise _layout_error("structure.nested_supplement_marker")
            open_marker = (index, opening.group(1), opening.group(2))
            continue
        if closing is None:
            raise _layout_error("structure.malformed_supplement_marker")
        if open_marker is None:
            raise _layout_error("structure.unmatched_supplement_marker")
        open_index, kind, supplement_id = open_marker
        if (closing.group(1), closing.group(2)) != (kind, supplement_id):
            raise _layout_error("structure.mismatched_supplement_marker")
        opening_line = lines[open_index]
        body = markdown[opening_line.end : line.start]
        if kind == "carryover" and body.strip():
            carryover_headings = sum(
                child.text == "## Watchlist Carryover" for child in lines[open_index + 1 : index]
            )
            if carryover_headings != 1:
                raise _layout_error("structure.carryover_heading")
        region_id = f"{kind}:{supplement_id}"
        candidates.append(
            _candidate(
                priority=priorities[kind],
                region_id=region_id,
                block=kind,  # type: ignore[arg-type]
                required=True,
                projection_policy="reader_visible",
                start=opening_line.start,
                end=line.end,
                content_start=opening_line.end,
                content_end=line.start,
            )
        )
        supplement_ids.append(supplement_id)
        open_marker = None
    if open_marker is not None:
        raise _layout_error("structure.unmatched_supplement_marker")
    if open_event is not None:
        raise _layout_error("structure.event_marker_identity")
    if len(set(supplement_ids)) != len(supplement_ids):
        raise _layout_error("structure.duplicate_supplement_id")
    if set(supplement_ids) != set(expectation.supplement_ids):
        raise _layout_error("structure.supplement_expectation")
    return tuple(candidates)


def _heading_candidate(
    *,
    lines: Sequence[_MarkdownLine],
    markdown_length: int,
    heading: str,
    expected: bool,
    priority: int,
    region_id: str,
    block: PublicBlockKind,
) -> _RegionCandidate | None:
    index = _one_line_index(
        _matching_line_indices(lines, heading),
        region_id=region_id,
        expected=expected,
    )
    if index is None:
        return None
    line = lines[index]
    end = _next_h2_start(lines, after_index=index, markdown_length=markdown_length)
    # Numeric fallback replaces only its contents, never the native details shell.
    end = min(
        end,
        next(
            (
                current.start
                for offset, current in enumerate(lines[index + 1 :], start=index + 1)
                if current.text == "</details>"
                and offset + 1 < len(lines)
                and lines[offset + 1].text == "<!-- /investo:market-data -->"
            ),
            markdown_length,
        ),
    )
    return _candidate(
        priority=priority,
        region_id=region_id,
        block=block,
        required=True,
        projection_policy="reader_visible",
        start=line.start,
        end=end,
        content_start=line.end,
        content_end=end,
    )


def _line_candidate(
    *,
    line: _MarkdownLine,
    priority: int,
    region_id: str,
    block: PublicBlockKind,
    required: bool,
    projection_policy: PublicProjectionPolicy = "reader_visible",
    prefix: str | None = None,
) -> _RegionCandidate:
    content_start = line.content_end if prefix is None else line.start + len(prefix)
    return _candidate(
        priority=priority,
        region_id=region_id,
        block=block,
        required=required,
        projection_policy=projection_policy,
        start=line.start,
        end=line.end,
        content_start=content_start,
        content_end=line.content_end,
    )


def _is_numbered_h2(line: str) -> bool:
    if not line.startswith("## ") or len(line) <= 3:
        return False
    character_name = unicode_name(line[3], "")
    return character_name.startswith(("CIRCLED DIGIT", "CIRCLED NUMBER"))


def _marker_regions_within(
    candidates: Sequence[_RegionCandidate],
    *,
    start: int,
    end: int,
) -> tuple[PublicDocumentRegion, ...]:
    return tuple(
        candidate.region
        for candidate in sorted(candidates, key=lambda item: item.region.start)
        if candidate.region.block in {"visual", "chart", "carryover"}
        and start <= candidate.region.start
        and candidate.region.end <= end
    )


def _container_residual_candidates(
    *,
    priority: int,
    primary_region_id: str,
    block: PublicBlockKind,
    start: int,
    end: int,
    primary_content_start: int,
    exclusions: Sequence[PublicDocumentRegion],
) -> tuple[_RegionCandidate, ...]:
    """Partition one H2-owned body around higher-priority marker spans."""

    residuals: list[_RegionCandidate] = []
    cursor = start
    continuation_ordinal = 1
    for exclusion in exclusions:
        if exclusion.start < cursor or exclusion.end > end:
            raise _layout_error("structure.overlapping_supplement_markers")
        if exclusion.start > cursor:
            is_primary = cursor == start
            region_id = (
                primary_region_id
                if is_primary
                else f"{primary_region_id}:continuation:{continuation_ordinal}"
            )
            residuals.append(
                _candidate(
                    priority=priority,
                    region_id=region_id,
                    block=block,
                    required=True,
                    projection_policy="reader_visible",
                    start=cursor,
                    end=exclusion.start,
                    content_start=primary_content_start if is_primary else cursor,
                    content_end=exclusion.start,
                )
            )
            if not is_primary:
                continuation_ordinal += 1
        cursor = exclusion.end
    if cursor < end:
        is_primary = cursor == start
        region_id = (
            primary_region_id
            if is_primary
            else f"{primary_region_id}:continuation:{continuation_ordinal}"
        )
        residuals.append(
            _candidate(
                priority=priority,
                region_id=region_id,
                block=block,
                required=True,
                projection_policy="reader_visible",
                start=cursor,
                end=end,
                content_start=primary_content_start if is_primary else cursor,
                content_end=end,
            )
        )
    if not residuals or residuals[0].region.region_id != primary_region_id:
        raise _layout_error(f"structure.missing.{primary_region_id}")
    return tuple(residuals)


def _trim_fully_claimed_container_suffixes(
    markdown: str,
    candidates: Sequence[_RegionCandidate],
) -> tuple[_RegionCandidate, ...]:
    """End H2 augmentation regions before fully owned trailing line regions."""

    trimmable = {"shared_macro", "crypto_indicators", "channel_anchors"}
    result = list(candidates)
    for index, container in enumerate(result):
        region = container.region
        if region.block not in trimmable:
            continue
        nested = sorted(
            (
                candidate.region
                for candidate in result
                if candidate is not container
                and region.content_start <= candidate.region.start
                and candidate.region.end <= region.end
            ),
            key=lambda child: child.start,
        )
        if not nested:
            continue
        cursor = nested[0].start
        suffix_is_claimed = True
        for child in nested:
            if child.start < cursor or markdown[cursor : child.start].strip():
                suffix_is_claimed = False
                break
            cursor = child.end
        if not suffix_is_claimed or markdown[cursor : region.end].strip():
            continue
        trimmed = replace(
            region,
            end=nested[0].start,
            content_end=min(region.content_end, nested[0].start),
        )
        result[index] = replace(container, region=trimmed)
    return tuple(result)


def _require_layout_region(
    layout: PublicDocumentLayout,
    region_id: str,
) -> PublicDocumentRegion:
    matches = tuple(region for region in layout.regions if region.region_id == region_id)
    if len(matches) != 1:
        raise ValueError("region_id must identify exactly one indexed region")
    return matches[0]


def _require_stable_region_ids(
    *,
    before: Sequence[PublicDocumentRegion],
    after: Sequence[PublicDocumentRegion],
    operation: str,
) -> None:
    if tuple(region.region_id for region in before) != tuple(region.region_id for region in after):
        raise ValueError(f"region IDs changed during {operation}")


def _reindex_public_document(
    markdown: str,
    *,
    expectation: PublicRegionExpectation,
) -> PublicDocumentLayout:
    if not isinstance(markdown, str):
        raise TypeError("markdown must be str")
    if not markdown:
        raise _layout_error("structure.empty")
    lines = _markdown_lines(markdown)
    candidates: list[_RegionCandidate] = []

    canonical_index = _one_line_index(
        _matching_line_indices(lines, _CANONICAL_DISCLAIMER_HEADING),
        region_id="disclaimer:canonical",
        expected=True,
    )
    assert canonical_index is not None
    canonical_line = lines[canonical_index]
    candidates.append(
        _candidate(
            priority=1,
            region_id="disclaimer:canonical",
            block="disclaimer",
            required=True,
            projection_policy="exact_disclaimer",
            start=canonical_line.start,
            end=len(markdown),
            content_start=canonical_line.end,
            content_end=len(markdown),
        )
    )

    shell_counts = (markdown.count(MARKET_DATA_OPEN), markdown.count(MARKET_DATA_CLOSE))
    market_close_start: int | None = None
    if shell_counts != (0, 0):
        if shell_counts != (1, 1):
            raise _layout_error("structure.market_data_details")
        shell_start = markdown.index(MARKET_DATA_OPEN)
        market_close_start = markdown.index(MARKET_DATA_CLOSE)
        if not shell_start < market_close_start < markdown.find("## ① 요약"):
            raise _layout_error("structure.market_data_details")

    diagnostics_index = _one_line_index(
        _matching_line_indices(lines, _DIAGNOSTICS_OPEN),
        region_id="diagnostics:quality",
        expected=True,
    )
    assert diagnostics_index is not None
    diagnostics_closes = tuple(
        index
        for index in range(diagnostics_index + 1, len(lines))
        if lines[index].text == _DIAGNOSTICS_CLOSE
        # Legacy generated documents can put diagnostics before our panel.
        # Exclude only its validated owned closing shell, never arbitrary tags.
        and lines[index].start != market_close_start
    )
    if not diagnostics_closes:
        raise _layout_error("structure.unmatched_diagnostics")
    diagnostics_close_index = diagnostics_closes[0]
    if any(
        line.text.startswith("<details")
        for line in lines[diagnostics_index + 1 : diagnostics_close_index + 1]
    ):
        raise _layout_error("structure.nested_diagnostics")
    if len(diagnostics_closes) > 1:
        raise _layout_error("structure.duplicate_diagnostics_close")
    diagnostics_line = lines[diagnostics_index]
    diagnostics_close = lines[diagnostics_close_index]
    candidates.append(
        _candidate(
            priority=2,
            region_id="diagnostics:quality",
            block="diagnostics",
            required=True,
            projection_policy="protected_diagnostics",
            start=diagnostics_line.start,
            end=diagnostics_close.end,
            content_start=diagnostics_line.end,
            content_end=diagnostics_close.start,
        )
    )
    candidates.extend(_marker_candidates(markdown, lines=lines, expectation=expectation))

    if shell_counts != (0, 0):
        for name, token in (("open", MARKET_DATA_OPEN), ("close", MARKET_DATA_CLOSE)):
            start = markdown.index(token)
            end = start + len(token)
            candidates.append(
                _candidate(
                    priority=3,
                    region_id=f"shell:market_data:{name}",
                    block="header",
                    required=True,
                    projection_policy="reader_visible",
                    start=start,
                    end=end,
                    content_start=end,
                    content_end=end,
                )
            )

    if expectation.canonical_preamble_required:
        summary_indices = _matching_line_indices(lines, "## 한눈에 보기")
        if len(summary_indices) > 1:
            raise _layout_error("structure.tldr_shape")
        if summary_indices:
            index = summary_indices[0]
            end = index + 1
            while end < len(lines):
                value = lines[end].text.strip()
                if value.startswith(("#", ">", "<", "![", "**뉴스 관측기간**:")):
                    break
                end += 1
            boundary = lines[end].start if end < len(lines) else len(markdown)
            candidates.append(
                _candidate(
                    priority=16,
                    region_id="summary:tldr",
                    block="first_viewport",
                    required=True,
                    projection_policy="reader_visible",
                    start=lines[index].start,
                    end=boundary,
                    content_start=lines[index].end,
                    content_end=boundary,
                )
            )

    conditional_headings = (
        (
            _SHARED_MACRO_HEADING,
            expectation.shared_macro_required,
            6,
            "macro:shared",
            "shared_macro",
        ),
        (
            _CRYPTO_INDICATOR_HEADING,
            expectation.crypto_indicators_required,
            7,
            "indicator:crypto",
            "crypto_indicators",
        ),
        (
            _CHANNEL_ANCHOR_HEADING,
            expectation.channel_anchors_required,
            8,
            "anchor:channel",
            "channel_anchors",
        ),
    )
    for heading, expected, priority, region_id, block in conditional_headings:
        found = _heading_candidate(
            lines=lines,
            markdown_length=len(markdown),
            heading=heading,
            expected=expected,
            priority=priority,
            region_id=region_id,
            block=block,  # type: ignore[arg-type]
        )
        if found is not None:
            candidates.append(found)

    cause_indices = _prefix_line_indices(lines, _CAUSE_PREFIX)
    if len(cause_indices) > 1:
        raise _layout_error("structure.duplicate.cause:cross_market")
    cause_index = cause_indices[0] if cause_indices else None
    if cause_index is not None:
        candidates.append(
            _line_candidate(
                line=lines[cause_index],
                priority=9,
                region_id="cause:cross_market",
                block="cause_map",
                required=False,
                prefix=_CAUSE_PREFIX,
            )
        )

    thesis_index = _one_line_index(
        _prefix_line_indices(lines, _THESIS_PREFIX),
        region_id="thesis:daily",
        expected=expectation.daily_thesis_required,
    )
    if thesis_index is not None:
        candidates.append(
            _line_candidate(
                line=lines[thesis_index],
                priority=10,
                region_id="thesis:daily",
                block="daily_thesis",
                required=True,
                prefix=_THESIS_PREFIX,
            )
        )

    navigation_index = _one_line_index(
        _prefix_line_indices(lines, _NAVIGATION_PREFIX),
        region_id="navigation:segments",
        expected=expectation.segmented_mode,
    )
    if navigation_index is not None:
        candidates.append(
            _line_candidate(
                line=lines[navigation_index],
                priority=11,
                region_id="navigation:segments",
                block="navigation",
                required=True,
                prefix=_NAVIGATION_PREFIX,
            )
        )

    short_disclaimer = (
        _SHORT_DISCLAIMER_CRYPTO if expectation.segment == CRYPTO else _SHORT_DISCLAIMER_EQUITY
    )
    other_short_disclaimer = (
        _SHORT_DISCLAIMER_EQUITY if expectation.segment == CRYPTO else _SHORT_DISCLAIMER_CRYPTO
    )
    if _matching_line_indices(lines, other_short_disclaimer):
        raise _layout_error("structure.wrong_segment_short_disclaimer")
    short_index = _one_line_index(
        _matching_line_indices(lines, short_disclaimer),
        region_id="disclaimer:short",
        expected=True,
    )
    assert short_index is not None
    candidates.append(
        _line_candidate(
            line=lines[short_index],
            priority=12,
            region_id="disclaimer:short",
            block="disclaimer",
            required=True,
            projection_policy="exact_disclaimer",
        )
    )

    expected_anchor_header = (
        _CRYPTO_ANCHOR_HEADER if expectation.segment == CRYPTO else _EQUITY_ANCHOR_HEADER
    )
    other_anchor_header = (
        _EQUITY_ANCHOR_HEADER if expectation.segment == CRYPTO else _CRYPTO_ANCHOR_HEADER
    )
    if _matching_line_indices(lines, other_anchor_header):
        raise _layout_error("structure.wrong_segment_anchor_header")
    anchor_index = _one_line_index(
        _matching_line_indices(lines, expected_anchor_header),
        region_id="anchor:market",
        expected=expectation.anchor_table_required,
    )
    if anchor_index is not None:
        if anchor_index + 1 >= len(lines) or lines[anchor_index + 1].text != _ANCHOR_DELIMITER:
            raise _layout_error("structure.anchor_delimiter")
        end_index = anchor_index + 2
        while end_index < len(lines) and lines[end_index].text.startswith("|"):
            end_index += 1
        if end_index == anchor_index + 2:
            raise _layout_error("structure.anchor_rows")
        anchor_end = lines[end_index].start if end_index < len(lines) else len(markdown)
        candidates.append(
            _candidate(
                priority=13,
                region_id="anchor:market",
                block="anchor_table",
                required=True,
                projection_policy="reader_visible",
                start=lines[anchor_index].start,
                end=anchor_end,
                content_start=lines[anchor_index + 1].end,
                content_end=anchor_end,
            )
        )

    watchpoint_index = _one_line_index(
        _matching_line_indices(lines, _WATCHPOINT_HEADING),
        region_id="watchpoints:section",
        expected=True,
    )
    assert watchpoint_index is not None
    watchpoint_line = lines[watchpoint_index]
    watchpoint_boundaries = tuple(
        position
        for position in (diagnostics_line.start, canonical_line.start)
        if position > watchpoint_line.start
    )
    if not watchpoint_boundaries:
        raise _layout_error("structure.watchpoint_order")
    watchpoint_end = min(watchpoint_boundaries)
    candidates.extend(
        _container_residual_candidates(
            priority=14,
            primary_region_id="watchpoints:section",
            block="watchpoints",
            start=watchpoint_line.start,
            end=watchpoint_end,
            primary_content_start=watchpoint_line.end,
            exclusions=_marker_regions_within(
                candidates,
                start=watchpoint_line.start,
                end=watchpoint_end,
            ),
        )
    )

    allowed_numbered = {
        *_SECTION_HEADINGS,
        _WATCHPOINT_HEADING,
        _CANONICAL_DISCLAIMER_HEADING,
        _SHARED_MACRO_HEADING,
        _CRYPTO_INDICATOR_HEADING,
        _CHANNEL_ANCHOR_HEADING,
    }
    if any(_is_numbered_h2(line.text) and line.text not in allowed_numbered for line in lines):
        raise _layout_error("structure.unexpected_numbered_h2")
    section_indices: list[int] = []
    for number, heading in enumerate(_SECTION_HEADINGS, start=1):
        section_index = _one_line_index(
            _matching_line_indices(lines, heading),
            region_id=f"section:{number}",
            expected=True,
        )
        assert section_index is not None
        section_indices.append(section_index)
    if section_indices != sorted(section_indices):
        raise _layout_error("structure.section_order")
    owned_h2s = {
        *_SECTION_HEADINGS,
        _WATCHPOINT_HEADING,
        _CANONICAL_DISCLAIMER_HEADING,
        _SHARED_MACRO_HEADING,
        _CRYPTO_INDICATOR_HEADING,
        _CHANNEL_ANCHOR_HEADING,
    }
    for number, section_index in enumerate(section_indices, start=1):
        section_line = lines[section_index]
        section_end = next(
            (line.start for line in lines[section_index + 1 :] if line.text in owned_h2s),
            len(markdown),
        )
        candidates.extend(
            _container_residual_candidates(
                priority=15,
                primary_region_id=f"section:{number}",
                block="section_body",
                start=section_line.start,
                end=section_end,
                primary_content_start=section_line.end,
                exclusions=_marker_regions_within(
                    candidates,
                    start=section_line.start,
                    end=section_end,
                ),
            )
        )

    expected_title = (
        f"# {expectation.target_date.isoformat()} {SEGMENT_LABELS[expectation.segment]} 시황"
    )
    if not lines or lines[0].text != expected_title:
        raise _layout_error("structure.header_title")
    candidates.append(
        _line_candidate(
            line=lines[0],
            priority=16,
            region_id="header:title",
            block="header",
            required=True,
        )
    )

    candidates = list(_trim_fully_claimed_container_suffixes(markdown, candidates))
    ordered = sorted(candidates, key=lambda item: (item.region.start, item.priority))
    region_ids = tuple(candidate.region.region_id for candidate in ordered)
    if len(set(region_ids)) != len(region_ids):
        raise _layout_error("structure.duplicate_region_id")
    for previous, current in pairwise(ordered):
        if current.region.start < previous.region.end:
            raise _layout_error("structure.overlapping_regions")

    first_section_start = lines[section_indices[0]].start
    first_viewport: list[_RegionCandidate] = []
    cursor = 0
    ordinal = 1
    for claimed in ordered:
        if claimed.region.start >= first_section_start:
            break
        if claimed.region.start > cursor:
            first_viewport.append(
                _candidate(
                    priority=17,
                    region_id=f"first_viewport:{ordinal}",
                    block="first_viewport",
                    required=True,
                    projection_policy="reader_visible",
                    start=cursor,
                    end=claimed.region.start,
                    content_start=cursor,
                    content_end=claimed.region.start,
                )
            )
            ordinal += 1
        cursor = claimed.region.end
    if cursor < first_section_start:
        first_viewport.append(
            _candidate(
                priority=17,
                region_id=f"first_viewport:{ordinal}",
                block="first_viewport",
                required=True,
                projection_policy="reader_visible",
                start=cursor,
                end=first_section_start,
                content_start=cursor,
                content_end=first_section_start,
            )
        )

    partition = sorted((*ordered, *first_viewport), key=lambda item: item.region.start)
    normalized: list[PublicDocumentRegion] = []
    cursor = 0
    for claimed in partition:
        region = claimed.region
        if region.start < cursor:
            raise _layout_error("structure.overlapping_regions")
        if region.start > cursor:
            gap = markdown[cursor : region.start]
            if cursor < first_section_start:
                raise _layout_error("structure.first_viewport_partition")
            if gap.strip() or not normalized:
                raise _layout_error("structure.unclaimed_bytes")
            normalized[-1] = replace(normalized[-1], end=region.start)
        normalized.append(region)
        cursor = region.end
    if cursor < len(markdown):
        gap = markdown[cursor:]
        if gap.strip() or not normalized:
            raise _layout_error("structure.unclaimed_bytes")
        normalized[-1] = replace(normalized[-1], end=len(markdown))
        cursor = len(markdown)
    if not normalized or normalized[0].start != 0 or cursor != len(markdown):
        raise _layout_error("structure.partition")
    if any(left.end != right.start for left, right in pairwise(normalized)):
        raise _layout_error("structure.partition")
    return PublicDocumentLayout(
        markdown=markdown,
        regions=tuple(normalized),
        expectation=expectation,
    )


@dataclass(frozen=True, slots=True)
class PublicBlockOutcome:
    region_id: str
    block: PublicBlockKind
    disposition: PublicBlockDisposition
    issue_codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.region_id:
            raise ValueError("region_id must not be empty")
        if self.block not in PUBLIC_BLOCK_KINDS:
            raise ValueError("block must be a known public block kind")
        if self.disposition not in _BLOCK_DISPOSITIONS:
            raise ValueError("block disposition is not supported")
        object.__setattr__(self, "issue_codes", _canonical_issue_codes(self.issue_codes))


@dataclass(frozen=True, slots=True)
class _OwnedSurfaceQualityFinding:
    """One canonical scanner finding assigned to exactly one E3 region."""

    region_id: str
    block: PublicBlockKind
    issue: SurfaceQualityIssue

    def __post_init__(self) -> None:
        if not self.region_id:
            raise ValueError("region_id must not be empty")
        if self.block not in PUBLIC_BLOCK_KINDS:
            raise ValueError("block must be a known public block kind")
        if not self.issue.code:
            raise ValueError("surface issue code must not be empty")


@dataclass(frozen=True, slots=True)
class _RegionDispositionDecision:
    """Redacted one-action plan for all findings owned by one region."""

    region_id: str
    block: PublicBlockKind
    issue_codes: tuple[str, ...]
    disposition: FinalizationIssueDisposition

    def __post_init__(self) -> None:
        if not self.region_id:
            raise ValueError("region_id must not be empty")
        if self.block not in PUBLIC_BLOCK_KINDS:
            raise ValueError("block must be a known public block kind")
        codes = _canonical_issue_codes(self.issue_codes)
        if not codes:
            raise ValueError("issue_codes must not be empty")
        if self.disposition not in FINALIZATION_DISPOSITION_PRECEDENCE:
            raise ValueError("disposition must be a supported policy decision")
        object.__setattr__(self, "issue_codes", codes)


def _resolve_owned_region_dispositions(
    layout: PublicDocumentLayout,
    findings: Sequence[_OwnedSurfaceQualityFinding],
) -> tuple[_RegionDispositionDecision, ...]:
    """Group findings by E3 region and choose one stable R10 disposition."""

    regions = {region.region_id: region for region in layout.regions}
    grouped: dict[str, list[_OwnedSurfaceQualityFinding]] = {}
    for finding in findings:
        region = regions.get(finding.region_id)
        if region is None or region.block != finding.block:
            raise _FinalizationInvariantError(
                phase="repaired",
                issue_code="invariant.finding_ownership",
            )
        grouped.setdefault(finding.region_id, []).append(finding)

    decisions: list[_RegionDispositionDecision] = []
    for region in layout.regions:
        region_findings = grouped.get(region.region_id)
        if not region_findings:
            continue
        issue_codes = tuple(sorted({finding.issue.code for finding in region_findings}))
        dispositions = {_owned_surface_disposition(finding) for finding in region_findings}
        disposition = next(
            candidate
            for candidate in FINALIZATION_DISPOSITION_PRECEDENCE
            if candidate in dispositions
        )
        decisions.append(
            _RegionDispositionDecision(
                region_id=region.region_id,
                block=region.block,
                issue_codes=issue_codes,
                disposition=disposition,
            )
        )
    return tuple(decisions)


def _owned_surface_disposition(
    finding: _OwnedSurfaceQualityFinding,
) -> FinalizationIssueDisposition:
    if finding.issue.link_shape is not None and finding.issue.region == "protected":
        return "block_segment"
    return surface_issue_disposition(
        finding.issue.code,
        finding.block,
        link_shape=finding.issue.link_shape,
    )


def _append_region_block_outcome(
    outcomes: Sequence[PublicBlockOutcome],
    decision: _RegionDispositionDecision,
) -> tuple[PublicBlockOutcome, ...]:
    """Record one redacted E3 outcome after the caller completes its action."""

    current = tuple(outcomes)
    if any(outcome.region_id == decision.region_id for outcome in current):
        raise _SegmentTrustBlockedError(
            phase="repaired",
            issue_codes=("document.fallback_repeat",),
        )
    if decision.disposition == "block_segment":
        raise _SegmentTrustBlockedError(
            phase="repaired",
            issue_codes=decision.issue_codes,
        )
    return (
        *current,
        PublicBlockOutcome(
            region_id=decision.region_id,
            block=decision.block,
            disposition=_FINALIZATION_TO_BLOCK_DISPOSITION[decision.disposition],
            issue_codes=decision.issue_codes,
        ),
    )


_REGION_SAFE_FALLBACK_TEXT: Final[Mapping[PublicBlockKind, str]] = MappingProxyType(
    {
        "shared_macro": PUBLIC_SHARED_MACRO_LIMITED_TEXT,
        "crypto_indicators": PUBLIC_INDICATOR_LIMITED_TEXT,
        "channel_anchors": PUBLIC_CHANNEL_ANCHOR_LIMITED_TEXT,
        "daily_thesis": PUBLIC_DAILY_THESIS_LIMITED_TEXT,
        "watchpoints": PUBLIC_WATCHPOINT_LIMITED_TEXT,
        "section_body": "검증된 수치 근거가 부족해 이 섹션의 정밀 판단을 보류합니다.",
        "first_viewport": (
            "> **오늘의 결론**: 검증된 입력이 부족해 시장 방향 판단을 보류합니다.\n"
            "> **핵심 동인**: 대표 가격과 주요 뉴스의 수집 공백을 우선 확인해야 합니다.\n"
            "> **주의할 점**: 다음 정상 수집 전까지 정밀 수치와 방향을 단정하지 않습니다."
        ),
    }
)


def _find_owned_surface_quality_issues(
    layout: PublicDocumentLayout,
) -> tuple[_OwnedSurfaceQualityFinding, ...]:
    """Run the canonical scanner once per E3 region with owned policy."""

    findings: list[_OwnedSurfaceQualityFinding] = []
    for region in layout.regions:
        # u153 recognizes TLDR values by their heading; keep that scan context
        # while the replaceable region contents still exclude the heading.
        start = region.start if region.region_id == "summary:tldr" else region.content_start
        body = layout.markdown[start : region.content_end]
        findings.extend(
            _OwnedSurfaceQualityFinding(
                region_id=region.region_id,
                block=region.block,
                issue=issue,
            )
            for issue in find_surface_quality_issues(body)
            # Protected diagnostics and disclaimer bytes are immutable, but a
            # link finding there must still reach their fail-closed policy.
            if region.projection_policy == "reader_visible"
            or issue.code in _SURFACE_LINK_ISSUE_CODES
            # The scanner treats the start of an isolated input as a document
            # first viewport. E3 scans region bodies in isolation, so retain a
            # summary finding only for the actual indexed viewport. Body-owned
            # meaning/watchpoint truncation has distinct codes and policy.
            if issue.code != "summary.truncated_mid_token" or region.block == "first_viewport"
        )
    return tuple(findings)


def _replace_region_with_safe_fallback(
    layout: PublicDocumentLayout,
    decision: _RegionDispositionDecision,
) -> PublicDocumentLayout:
    if decision.region_id == "summary:tldr":
        # A defective TLDR must not replace adjacent, valid notification callouts.
        # A neighboring callout may itself still await its one repair. Use
        # fixed fallback values here so its malformed link is not resurrected.
        bullets = "\n".join(f"- {value}" for value in tldr_fallback_items(""))
        return layout.replace_region_body(decision.region_id, f"\n{bullets}\n\n")
    if decision.block == "first_viewport" and not _SURFACE_LINK_ISSUE_CODES.intersection(
        decision.issue_codes
    ):
        updated = layout
        if "watermark.window_bracket" in decision.issue_codes:
            region = _require_layout_region(updated, decision.region_id)
            body = updated.markdown[region.content_start : region.content_end]
            replacement_body = replace_timestamp_watermark_line(
                body,
                target_date=updated.expectation.target_date,
                segment=updated.expectation.segment,
            )
            if replacement_body != body:
                updated = updated.replace_region_body(decision.region_id, replacement_body)
        if "summary.truncated_mid_token" in decision.issue_codes:
            repaired = repair_first_viewport_summary(updated.markdown)
            if repaired != updated.markdown:
                updated = PublicDocumentLayout.reindex(
                    repaired,
                    expectation=updated.expectation,
                )
        if updated.markdown != layout.markdown:
            return PublicDocumentLayout.reindex(
                updated.markdown,
                expectation=updated.expectation,
            )
    fallback = _REGION_SAFE_FALLBACK_TEXT.get(decision.block)
    if fallback is None:
        raise _SegmentTrustBlockedError(
            phase="repaired",
            issue_codes=("document.fallback_unavailable",),
        )
    return layout.replace_region_body(decision.region_id, f"\n{fallback}\n\n")


def _repair_owned_region_once(
    layout: PublicDocumentLayout,
    decision: _RegionDispositionDecision,
) -> PublicDocumentLayout:
    region = _require_layout_region(layout, decision.region_id)
    body = layout.markdown[region.content_start : region.content_end]
    repaired_body = body
    has_link_issue = bool(_SURFACE_LINK_ISSUE_CODES.intersection(decision.issue_codes))
    if has_link_issue:
        repaired_body = repair_surface_link_targets(repaired_body)
        if repaired_body == body:
            return layout
    if any(code not in _SURFACE_LINK_ISSUE_CODES for code in decision.issue_codes):
        repaired_body = repair_surface_artifacts(repaired_body)
    if has_link_issue and decision.block == "first_viewport":
        # The explicit TLDR region owns only contents; give u153 its existing
        # heading context, then retain just the bounded repaired contents.
        prefix = "## 한눈에 보기\n" if decision.region_id == "summary:tldr" else ""
        repaired_body = bound_first_viewport_snippets(prefix + repaired_body)
        repaired_body = repair_first_viewport_summary(repaired_body)
        if prefix:
            repaired_body = repaired_body.removeprefix(prefix)
    if (
        has_link_issue
        and decision.block == "section_body"
        and decision.region_id.startswith(("section:2", "section:3", "section:4", "section:5"))
    ):
        repaired_body = normalize_meaning_region_body(
            repaired_body,
            segment=layout.expectation.segment,
        )
    if repaired_body == body:
        return layout
    return layout.replace_region_body(decision.region_id, repaired_body)


def _apply_region_disposition_once(
    layout: PublicDocumentLayout,
    decision: _RegionDispositionDecision,
) -> PublicDocumentLayout:
    if decision.disposition == "record_warning":
        return layout
    if decision.disposition == "repair":
        return _repair_owned_region_once(layout, decision)
    if decision.disposition == "replace_block":
        return _replace_region_with_safe_fallback(layout, decision)
    if decision.disposition == "omit_optional_block":
        return layout.omit_optional_region(decision.region_id)
    raise _SegmentTrustBlockedError(
        phase="repaired",
        issue_codes=decision.issue_codes,
    )


@dataclass(frozen=True, slots=True, init=False)
class PublicDocumentDraft:
    segment: MarketSegment
    target_date: date
    source_briefing: Briefing
    layout: PublicDocumentLayout
    phase: PublicDocumentPhase
    limitation_reasons: tuple[PublicLimitationReason, ...] = ()
    watchpoint_synthesized: int = 0
    block_outcomes: tuple[PublicBlockOutcome, ...] = ()
    numeric_containment_outcomes: tuple[NumericContainmentOutcome, ...] = ()
    notification_summary: PublicNotificationSummary | None = None
    surviving_event_ids: tuple[str, ...] = ()
    numeric_watchpoint_baseline: NumericWatchpointBaseline | None = field(default=None, repr=False)
    watchpoint_companion: CompanionOutcome | None = None
    event_watchpoints: tuple[EventWatchpoint, ...] = field(default=(), repr=False)
    _validation_witness: object | None = field(default=None, repr=False, compare=False)

    def __new__(cls) -> Self:
        raise TypeError("PublicDocumentDraft is created only by lifecycle transitions")


_VALIDATED_DRAFT_WITNESS: Final[object] = object()


def _construct_draft(
    *,
    segment: MarketSegment,
    target_date: date,
    source_briefing: Briefing,
    layout: PublicDocumentLayout,
    phase: PublicDocumentPhase,
    limitation_reasons: Sequence[PublicLimitationReason] = (),
    watchpoint_synthesized: int = 0,
    block_outcomes: Sequence[PublicBlockOutcome] = (),
    numeric_containment_outcomes: Sequence[NumericContainmentOutcome] = (),
    notification_summary: PublicNotificationSummary | None = None,
    surviving_event_ids: Sequence[str] = (),
    numeric_watchpoint_baseline: NumericWatchpointBaseline | None = None,
    watchpoint_companion: CompanionOutcome | None = None,
    event_watchpoints: Sequence[EventWatchpoint] = (),
    validation_witness: object | None = None,
) -> PublicDocumentDraft:
    if phase not in _PHASES:
        raise ValueError("unknown public-document phase")
    if source_briefing.target_date != target_date:
        raise ValueError("source briefing target_date must match draft")
    if layout.expectation.segment != segment:
        raise ValueError("layout expectation segment must match draft")
    if layout.expectation.target_date != target_date:
        raise ValueError("layout expectation target_date must match draft")
    reasons = tuple(dict.fromkeys(limitation_reasons))
    if any(reason not in _LIMITATION_REASONS for reason in reasons):
        raise ValueError("limitation_reasons contains an unsupported reason")
    if type(watchpoint_synthesized) is not int or watchpoint_synthesized < 0:
        raise ValueError("watchpoint_synthesized must be a non-negative int")
    outcomes = tuple(block_outcomes)
    if len({outcome.region_id for outcome in outcomes}) != len(outcomes):
        raise ValueError("block_outcomes must contain at most one outcome per region")
    numeric_outcomes = tuple(numeric_containment_outcomes)
    if any(
        outcome.segment != segment or outcome.target_date != target_date
        for outcome in numeric_outcomes
    ):
        raise ValueError("numeric containment outcome identity must match draft")
    if phase == "validated":
        if validation_witness is not _VALIDATED_DRAFT_WITNESS:
            raise ValueError("validated draft requires the terminal-validation witness")
        if notification_summary is None:
            raise ValueError("validated draft requires notification_summary")
        if (
            notification_summary.segment != segment
            or notification_summary.target_date != target_date
        ):
            raise ValueError("notification_summary identity must match draft")
    elif notification_summary is not None or validation_witness is not None:
        raise ValueError("notification summary/witness is only legal in validated phase")

    draft = object.__new__(PublicDocumentDraft)
    object.__setattr__(draft, "segment", segment)
    object.__setattr__(draft, "target_date", target_date)
    object.__setattr__(draft, "source_briefing", source_briefing)
    object.__setattr__(draft, "layout", layout)
    object.__setattr__(draft, "phase", phase)
    object.__setattr__(draft, "limitation_reasons", reasons)
    object.__setattr__(draft, "watchpoint_synthesized", watchpoint_synthesized)
    object.__setattr__(draft, "block_outcomes", outcomes)
    object.__setattr__(draft, "numeric_containment_outcomes", numeric_outcomes)
    object.__setattr__(draft, "notification_summary", notification_summary)
    object.__setattr__(draft, "surviving_event_ids", tuple(surviving_event_ids))
    object.__setattr__(draft, "numeric_watchpoint_baseline", numeric_watchpoint_baseline)
    object.__setattr__(draft, "watchpoint_companion", watchpoint_companion)
    object.__setattr__(draft, "event_watchpoints", tuple(event_watchpoints))
    object.__setattr__(draft, "_validation_witness", validation_witness)
    return draft


def _new_generated_draft(
    briefing: Briefing,
    *,
    segment: MarketSegment,
    layout: PublicDocumentLayout,
) -> PublicDocumentDraft:
    if layout.markdown != briefing.rendered_markdown:
        raise ValueError("generated draft layout must equal generated briefing markdown")
    return _construct_draft(
        segment=segment,
        target_date=briefing.target_date,
        source_briefing=briefing,
        layout=layout,
        phase="generated",
    )


def _accumulate_watchpoint_result(
    draft: PublicDocumentDraft,
    result: WatchpointRenderResult,
) -> PublicDocumentDraft:
    """Carry a typed phase-1 watchpoint outcome on E2 before projection.

    The assembly caller owns ``result.markdown`` and advances the reindexed
    layout separately. This helper prevents later phases from rediscovering
    watchpoint availability by parsing the reader-facing Korean copy.
    """

    if draft.phase != "generated":
        raise ValueError("watchpoint result can only be accumulated during assembly")
    limitation_reasons = tuple(
        dict.fromkeys((*draft.limitation_reasons, *result.limitation_reasons))
    )
    if (
        limitation_reasons == draft.limitation_reasons
        and result.synthesized_card_count == draft.watchpoint_synthesized
    ):
        return draft
    return _construct_draft(
        segment=draft.segment,
        target_date=draft.target_date,
        source_briefing=draft.source_briefing,
        layout=draft.layout,
        phase=draft.phase,
        limitation_reasons=limitation_reasons,
        watchpoint_synthesized=result.synthesized_card_count,
        block_outcomes=draft.block_outcomes,
        numeric_containment_outcomes=draft.numeric_containment_outcomes,
    )


def _transition_draft(
    draft: PublicDocumentDraft,
    *,
    next_phase: PublicDocumentPhase,
    layout: PublicDocumentLayout | None = None,
    limitation_reasons: Sequence[PublicLimitationReason] | None = None,
    block_outcomes: Sequence[PublicBlockOutcome] | None = None,
    numeric_containment_outcomes: Sequence[NumericContainmentOutcome] | None = None,
    notification_summary: PublicNotificationSummary | None = None,
    surviving_event_ids: Sequence[str] | None = None,
    numeric_watchpoint_baseline: NumericWatchpointBaseline | None = None,
    watchpoint_companion: CompanionOutcome | None = None,
    event_watchpoints: Sequence[EventWatchpoint] | None = None,
    watchpoint_synthesized: int | None = None,
) -> PublicDocumentDraft:
    current_index = _PHASES.index(draft.phase)
    if current_index + 1 >= len(_PHASES) or _PHASES[current_index + 1] != next_phase:
        raise ValueError(f"invalid public-document phase transition: {draft.phase}->{next_phase}")
    witness = _VALIDATED_DRAFT_WITNESS if next_phase == "validated" else None
    return _construct_draft(
        segment=draft.segment,
        target_date=draft.target_date,
        source_briefing=draft.source_briefing,
        layout=draft.layout if layout is None else layout,
        phase=next_phase,
        limitation_reasons=(
            draft.limitation_reasons if limitation_reasons is None else limitation_reasons
        ),
        watchpoint_synthesized=(
            draft.watchpoint_synthesized
            if watchpoint_synthesized is None
            else watchpoint_synthesized
        ),
        block_outcomes=draft.block_outcomes if block_outcomes is None else block_outcomes,
        numeric_containment_outcomes=(
            draft.numeric_containment_outcomes
            if numeric_containment_outcomes is None
            else numeric_containment_outcomes
        ),
        notification_summary=notification_summary,
        surviving_event_ids=(
            draft.surviving_event_ids if surviving_event_ids is None else surviving_event_ids
        ),
        numeric_watchpoint_baseline=(
            draft.numeric_watchpoint_baseline
            if numeric_watchpoint_baseline is None
            else numeric_watchpoint_baseline
        ),
        watchpoint_companion=(
            draft.watchpoint_companion if watchpoint_companion is None else watchpoint_companion
        ),
        event_watchpoints=(
            draft.event_watchpoints if event_watchpoints is None else event_watchpoints
        ),
        validation_witness=witness,
    )


def _observed_supplement_ids(markdown: str) -> tuple[str, ...]:
    """Return canonical opening-marker IDs from a preassembled draft."""

    return tuple(
        match.group(2)
        for line in markdown.splitlines()
        if (match := _MARKER_LINE_RE.fullmatch(line)) is not None
    )


def _build_region_expectation(
    briefing: Briefing,
    *,
    segment: MarketSegment,
    context: PublicDocumentContext,
) -> PublicRegionExpectation:
    """Build the final-layout expectation from typed producer inputs."""

    declared_supplements = context.supplements_by_segment.get(segment, ())
    declared_ids = tuple(supplement.supplement_id for supplement in declared_supplements)
    observed_ids = _observed_supplement_ids(briefing.rendered_markdown)
    if declared_ids and set(declared_ids) != set(observed_ids):
        raise _FinalizationInvariantError(
            phase="generated",
            issue_code="invariant.supplement_input",
        )
    supplement_ids = declared_ids or observed_ids
    anchors = context.anchors_by_segment.get(segment, ())
    items = context.items_by_segment.get(segment, ())
    bundle_context = context.bundle_context
    channel_block = render_channel_anchor_block(
        segment,
        anchors=anchors,
        crypto_items=items if segment == CRYPTO else (),
        source_items=items,
    )
    daily_thesis_required = bool(
        bundle_context is not None
        and render_daily_thesis_line(
            bundle_context.daily_thesis_decision,
            segment=segment,
        )
    )
    return PublicRegionExpectation(
        target_date=context.target_date,
        segment=segment,
        segmented_mode=True,
        supplement_ids=supplement_ids,
        shared_macro_required=bool(
            bundle_context is not None and bundle_context.shared_macro_block
        ),
        crypto_indicators_required=segment == CRYPTO and bool(items),
        channel_anchors_required=bool(channel_block),
        daily_thesis_required=daily_thesis_required,
        anchor_table_required=bool(anchors),
    )


def _default_draft_factory(
    briefing: Briefing,
    segment: MarketSegment,
    context: PublicDocumentContext,
) -> PublicDocumentDraft:
    expectation = _build_region_expectation(
        briefing,
        segment=segment,
        context=context,
    )
    return _new_generated_draft(
        briefing,
        segment=segment,
        layout=PublicDocumentLayout(
            markdown=briefing.rendered_markdown,
            regions=(),
            expectation=expectation,
        ),
    )


def _event_payload_for_draft(
    draft: PublicDocumentDraft, context: PublicDocumentContext
) -> EventGenerationPayload | None:
    payload = context.event_payloads_by_segment.get(draft.segment)
    if payload is None:
        return None
    minimal = build_data_limited_briefing(draft.target_date, draft.segment)
    fields = (
        "market_summary",
        "key_issues",
        "sector_flow",
        "indicators_events",
        "notable_tickers",
        "today_watch",
    )
    if all(getattr(draft.source_briefing, name) == getattr(minimal, name) for name in fields):
        section = re.search(
            r"(?ms)^## ② 전일 핵심 이슈[^\n]*\n(.*?)(?=^## |\Z)", draft.layout.markdown
        )
        if section is not None:
            body = section.group(1)
            if "investo:block event:" not in draft.layout.markdown and clean_public_summary_text(
                minimal.key_issues
            ) in clean_public_summary_text(body):
                # Recognize the existing deterministic fallback, not a marker
                # supplied by a model. Hard gates still use the raw context.
                return None
    return payload


def _assemble_phase_one_reader_draft(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
) -> PublicDocumentDraft:
    """Run the typed reader collaborator and advance one E2 draft.

    This is the concrete phase-handler slice used by the sealed lifecycle. The
    default orchestrator still reaches the dict compatibility wrapper until
    the Step 5 finalizer switch, but the E2 assembly path cannot discard the
    typed watchpoint result: exactly one result is required for this segment
    and accumulated before the ``assembled`` transition.
    """

    if draft.target_date != context.target_date or draft.segment not in context.expected_segments:
        raise ValueError("reader assembly context identity must match draft")
    observed: list[WatchpointRenderResult] = []
    event_observed: list[tuple[NumericWatchpointBaseline, WatchpointComposition]] = []

    def observe(segment: MarketSegment, result: WatchpointRenderResult) -> None:
        if segment != draft.segment or observed:
            raise ValueError("reader assembly must produce exactly one matching watchpoint result")
        observed.append(result)

    def observe_events(
        segment: MarketSegment,
        baseline: NumericWatchpointBaseline,
        composition: WatchpointComposition,
    ) -> None:
        if segment != draft.segment or event_observed:
            raise ValueError("reader assembly must produce exactly one matching watchpoint result")
        event_observed.append((baseline, composition))

    event_payload = _event_payload_for_draft(draft, context)
    if event_payload is not None:
        original_codes = _collect_non_surface_hard_gate_codes(draft, context)
        # Generated layouts deliberately have no indexed regions yet. Reuse
        # the numeric owner's raw section boundary before composition can
        # discard a row and before the ordinary domestic containment pass.
        watchpoint_span = watchpoint_content_span(draft.layout.markdown)
        watchpoint_numeric_findings = watchpoint_span is not None and any(
            watchpoint_span[0] <= finding.start < watchpoint_span[1]
            for finding in _scan_terminal_anchor_assertions_for_layout(draft, context, draft.layout)
        )
        # Keep domestic numeric containment with its existing owner. Every
        # other hard finding survives before summary/presentation mutation.
        preserved_codes = tuple(
            code
            for code in original_codes
            if code != "numeric.anchor_assertion"
            or draft.segment != DOMESTIC_EQUITY
            or watchpoint_numeric_findings
        )
        if preserved_codes:
            raise _SegmentTrustBlockedError(phase="assembled", issue_codes=preserved_codes)

    try:
        source_markdown = unwrap_market_data(draft.source_briefing.rendered_markdown)
        source_briefing = draft.source_briefing.model_copy(
            update={"rendered_markdown": source_markdown}
        )
        rewritten = apply_reader_format_to_segments(
            {draft.segment: source_briefing},
            anchors_by_segment=context.anchors_by_segment,
            bundle_context=context.bundle_context,
            items_by_segment=context.items_by_segment,
            _watchpoint_result_observer=observe,
            _watchpoint_preserved_fragments_by_segment={
                draft.segment: tuple(
                    _render_supplement_block(supplement)
                    for supplement in context.supplements_by_segment.get(draft.segment, ())
                )
            },
            _defer_domestic_terminal_gates=True,
            _event_segments=(draft.segment,) if event_payload is not None else (),
            _event_payloads_by_segment=(
                {draft.segment: event_payload} if event_payload is not None else {}
            ),
            _event_watchpoint_observer=observe_events,
        )
    except NumericAnchorReconciliationError as exc:
        raise _SegmentTrustBlockedError(
            phase="assembled",
            issue_codes=("numeric.anchor_assertion",),
        ) from exc
    except ComplianceLanguageError as exc:
        raise _SegmentTrustBlockedError(
            phase="assembled",
            issue_codes=("compliance.language",),
        ) from exc
    if len(observed) != 1 or set(rewritten) != {draft.segment}:
        raise ValueError("reader assembly must produce exactly one segment result")
    if len(event_observed) != int(event_payload is not None):
        raise ValueError("reader assembly must produce exactly one matching watchpoint result")
    accumulated = _accumulate_watchpoint_result(draft, observed[0])
    active_segments = context.active_segments
    if active_segments is None or draft.segment not in active_segments:
        raise ValueError("reader assembly requires an active segment context")
    assembled_briefing = _assemble_phase_one_presentation_briefing(
        rewritten[draft.segment],
        target_date=context.target_date,
        segment=draft.segment,
        active_segments=active_segments,
    )
    if event_payload is not None:
        # Only summaries are assembled here. Section ② already came from the
        # canonical renderer; regenerating it would resurrect removed events.
        markdown = assembled_briefing.rendered_markdown
        original_numeric = _scan_terminal_anchor_assertions_for_layout(draft, context, draft.layout)
        # A summary replacement must not hide a numeric claim that the normal
        # domestic containment pass still needs to observe.
        if original_numeric:
            section_one = draft.layout.markdown.find("## ① 요약")
            if any(finding.start < section_one for finding in original_numeric):
                raise _SegmentTrustBlockedError(
                    phase="assembled", issue_codes=("numeric.anchor_assertion",)
                )
        markdown = reconcile_event_summaries(
            markdown, event_payload, terminal_events(markdown, event_payload)
        )
        assembled_briefing = assembled_briefing.model_copy(update={"rendered_markdown": markdown})
    verified_report = verify_core_facts(
        assembled_briefing.rendered_markdown,
        context.items_by_segment.get(draft.segment, ()),
    )
    assembled_briefing = _assemble_phase_one_body_evidence(
        assembled_briefing,
        segment=draft.segment,
        source_outcomes=segment_source_outcomes(
            draft.segment,
            context.source_outcomes,
        ),
        verified_facts=tuple(verified_report.verified),
    )
    news_consumed = context.news_window_consumptions_by_segment.get(draft.segment, ())
    if news_consumed and context.news_window_plan is not None:
        news_block = render_news_observation(
            context.news_window_plan,
            segment=draft.segment,
            consumed=news_consumed,
            coverage=context.news_window_coverage,
        )
        markdown = assembled_briefing.rendered_markdown
        if news_block not in markdown:
            starts = [
                markdown.find(heading)
                for heading in (
                    "## ① 요약",
                    _SHARED_MACRO_HEADING,
                    _CRYPTO_INDICATOR_HEADING,
                    _CHANNEL_ANCHOR_HEADING,
                )
                if heading in markdown
            ]
            if not starts:
                raise ValueError("news observation requires the canonical first section")
            position = min(starts)
            markdown = markdown[:position] + news_block + "\n\n" + markdown[position:]
            assembled_briefing = assembled_briefing.model_copy(
                update={"rendered_markdown": markdown}
            )
    # Compose after every producer (including event/news summaries). The shell
    # changes presentation only; all numeric children keep their own trust regions.
    markdown = compose_canonical_preamble(
        assembled_briefing.rendered_markdown,
        title=f"# {context.target_date.isoformat()} {SEGMENT_LABELS[draft.segment]} 시황",
    )
    layout = PublicDocumentLayout.reindex(
        markdown,
        expectation=replace(draft.layout.expectation, canonical_preamble_required=True),
    )
    return _transition_draft(
        accumulated,
        next_phase="assembled",
        layout=layout,
        numeric_watchpoint_baseline=event_observed[0][0] if event_observed else None,
        watchpoint_companion=event_observed[0][1].companion if event_observed else None,
        event_watchpoints=event_observed[0][1].event_watchpoints if event_observed else (),
    )


def _project_assembled_draft(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
) -> PublicDocumentDraft:
    """Run the canonical u108 projection at the E2 phase boundary."""

    if draft.target_date != context.target_date or draft.segment not in context.expected_segments:
        raise ValueError("projection context identity must match draft")
    coverage_limitations = _derive_public_limitation_reasons(
        coverage=context.coverage_by_segment[draft.segment],
        source_outcomes=context.source_outcomes,
    )
    typed_limitations = tuple(dict.fromkeys((*coverage_limitations, *draft.limitation_reasons)))
    layout = project_public_markdown(
        draft.layout,
        limitation_reasons=typed_limitations,
    )
    return _transition_draft(
        draft,
        next_phase="projected",
        layout=layout,
        limitation_reasons=typed_limitations,
    )


def _repair_projected_draft(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
) -> PublicDocumentDraft:
    """Apply one bounded R8/R10 containment pass to the projected layout."""

    if draft.phase != "projected":
        raise ValueError("surface containment requires a projected draft")
    if draft.target_date != context.target_date or draft.segment not in context.expected_segments:
        raise ValueError("surface containment context identity must match draft")

    layout = draft.layout
    decisions = _resolve_owned_region_dispositions(
        layout,
        _find_owned_surface_quality_issues(layout),
    )
    # Surface replacement must never erase evidence owned by a stricter trust
    # gate. Snapshot numeric/entity/compliance findings on the projected bytes
    # and fail closed before the first mutating presentation action. Domestic
    # numeric-only inputs retain their existing bounded containment path when
    # no surface mutation competes with that evidence.
    mutating_decisions = tuple(
        decision for decision in decisions if decision.disposition in _MUTATING_SURFACE_DISPOSITIONS
    )
    event_payload = _event_payload_for_draft(draft, context)
    event_codes = (
        event_hard_issue_codes(layout.markdown, event_payload) if event_payload is not None else ()
    )
    if event_codes:
        raise _SegmentTrustBlockedError(phase="repaired", issue_codes=event_codes)
    non_surface_hard_codes = (
        _collect_non_surface_hard_gate_codes(
            draft,
            context,
            layout=layout,
        )
        if mutating_decisions
        else ()
    )
    if non_surface_hard_codes and mutating_decisions:
        actionable_decisions = tuple(
            decision for decision in decisions if decision.disposition != "record_warning"
        )
        raise _SegmentTrustBlockedError(
            phase="repaired",
            issue_codes=_canonical_issue_codes(
                (
                    *non_surface_hard_codes,
                    *(code for decision in actionable_decisions for code in decision.issue_codes),
                )
            ),
        )
    outcomes = draft.block_outcomes
    attempted_region_ids: set[str] = set()
    for decision in decisions:
        if decision.region_id in attempted_region_ids:
            raise _SegmentTrustBlockedError(
                phase="repaired",
                issue_codes=("document.fallback_repeat",),
            )
        attempted_region_ids.add(decision.region_id)
        if decision.disposition == "block_segment":
            # Preserve the projected bytes so the single terminal snapshot can
            # collect this finding together with every other hard gate.
            continue
        prior_layout = layout
        layout = _apply_region_disposition_once(layout, decision)
        if decision.disposition != "record_warning" and layout.markdown == prior_layout.markdown:
            continue
        outcomes = _append_region_block_outcome(outcomes, decision)
        if decision.disposition == "record_warning":
            for issue_code in decision.issue_codes:
                _surface_logger.warning(
                    "surface_quality.%s segment=%s",
                    issue_code,
                    draft.segment,
                    extra={
                        "segment": draft.segment,
                        "code": issue_code,
                    },
                )

    layout = project_public_markdown(
        layout,
        limitation_reasons=draft.limitation_reasons,
    )
    layout = PublicDocumentLayout.reindex(
        layout.markdown,
        expectation=draft.layout.expectation,
    )

    anchor_findings = _scan_terminal_anchor_assertions_for_layout(draft, context, layout)
    if anchor_findings and draft.segment == DOMESTIC_EQUITY:
        original_gate_snapshot = _collect_terminal_hard_gates(draft, context, layout=layout)
        if original_gate_snapshot.issue_codes != ("numeric.anchor_assertion",):
            raise _SegmentTrustBlockedError(
                phase="repaired",
                issue_codes=_terminal_failure_issue_codes(original_gate_snapshot),
            )
        plan = plan_numeric_containment(
            layout,
            anchor_findings,
            target_date=draft.target_date,
            fallback_text_by_block=_REGION_SAFE_FALLBACK_TEXT,
        )
        if plan.requires_minimal:
            raise _MinimalFallbackRequestError(_minimal_fallback_outcomes(layout, anchor_findings))
        original_numeric_layout = layout
        containment = apply_numeric_containment_plan(layout, plan)
        layout = project_public_markdown(
            containment.layout,
            limitation_reasons=draft.limitation_reasons,
        )
        layout = PublicDocumentLayout.reindex(
            layout.markdown,
            expectation=draft.layout.expectation,
        )
        if _scan_terminal_anchor_assertions_for_layout(draft, context, layout):
            raise _MinimalFallbackRequestError(
                _minimal_fallback_outcomes(original_numeric_layout, anchor_findings)
            )
        outcomes = _merge_numeric_omission_block_outcomes(
            original_numeric_layout,
            outcomes,
            containment.outcomes,
        )
        numeric_outcomes = (*draft.numeric_containment_outcomes, *containment.outcomes)
    else:
        numeric_outcomes = draft.numeric_containment_outcomes

    surviving_event_ids = draft.surviving_event_ids
    watchpoint_composition: WatchpointComposition | None = None
    limitation_reasons = draft.limitation_reasons
    if event_payload is not None:
        # Snapshot before removing incomplete events or replacing dependent
        # summaries. Existing hard gates remain authoritative.
        hard_codes = _collect_non_surface_hard_gate_codes(draft, context, layout=layout)
        if hard_codes:
            raise _SegmentTrustBlockedError(phase="repaired", issue_codes=hard_codes)
        allowed = tuple(event.event_id for event in event_payload.plan.selected)
        for _ in range(len(allowed) + 1):
            markdown, survivors = reconcile_event_blocks(
                layout.markdown, event_payload, surviving_event_ids=allowed
            )
            if not set(survivors) <= set(allowed):
                raise _SegmentTrustBlockedError(
                    phase="repaired", issue_codes=("event.reconciliation_unstable",)
                )
            if draft.numeric_watchpoint_baseline is not None:
                provisional = terminal_events(
                    markdown, event_payload, surviving_event_ids=survivors
                )
                built = build_event_watchpoints(
                    event_payload,
                    surviving_event_ids=tuple(event.event_id for event in provisional),
                    source_limited_event_ids=tuple(
                        event.event_id
                        for event in provisional
                        if not event.source_locators_complete
                    ),
                )
                watchpoint_composition = compose_event_watchpoints(
                    markdown,
                    draft.numeric_watchpoint_baseline,
                    built,
                    preserved_fragments=tuple(
                        _render_supplement_block(supplement)
                        for supplement in context.supplements_by_segment.get(draft.segment, ())
                    ),
                )
                markdown = wrap_numbers_bold(watchpoint_composition.result.markdown)
                limitation_reasons = (
                    tuple(
                        reason
                        for reason in draft.limitation_reasons
                        if reason != "watchpoint_unavailable"
                    )
                    + watchpoint_composition.result.limitation_reasons
                )
            layout = PublicDocumentLayout.reindex(markdown, expectation=layout.expectation)
            observed = tuple(
                event.event_id
                for event in terminal_events(
                    layout.markdown, event_payload, surviving_event_ids=survivors
                )
            )
            if observed == survivors:
                surviving_event_ids = survivors
                break
            allowed = survivors
        else:
            raise _SegmentTrustBlockedError(
                phase="repaired", issue_codes=("event.reconciliation_unstable",)
            )

    if layout.expectation.canonical_preamble_required:
        # Existing u150/numeric containment can replace the summary region.
        # Reuse repaired callouts and move-only composition before final gates;
        # no hidden evidence or post-seal rewrite is introduced.
        markdown = compose_canonical_preamble(
            layout.markdown,
            title=f"# {draft.target_date.isoformat()} {SEGMENT_LABELS[draft.segment]} 시황",
        )
        layout = PublicDocumentLayout.reindex(markdown, expectation=layout.expectation)
    return _transition_draft(
        draft,
        next_phase="repaired",
        layout=layout,
        block_outcomes=outcomes,
        numeric_containment_outcomes=numeric_outcomes,
        surviving_event_ids=surviving_event_ids,
        limitation_reasons=limitation_reasons,
        watchpoint_companion=(
            watchpoint_composition.companion if watchpoint_composition is not None else None
        ),
        event_watchpoints=(
            watchpoint_composition.event_watchpoints if watchpoint_composition is not None else None
        ),
        watchpoint_synthesized=(
            watchpoint_composition.result.synthesized_card_count
            if watchpoint_composition is not None
            else None
        ),
    )


def _scan_terminal_entity_fact_claims(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
) -> tuple[EntityFactViolation, ...]:
    """Run the existing entity guard with the immutable E1 observation clock."""

    if draft.target_date != context.target_date or draft.segment not in context.expected_segments:
        raise ValueError("entity guard context identity must match draft")
    return _scan_terminal_entity_fact_markdown(
        draft.layout.markdown,
        segment=draft.segment,
        fact_bundle=context.fact_bundle,
        target_date=context.target_date,
        entity_observed_at_utc=context.entity_observed_at_utc,
    )


def _scan_terminal_anchor_assertions(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
) -> tuple[AnchorAssertionFinding, ...]:
    """Run the exact read-only numeric-anchor gate on final layout bytes."""

    if draft.target_date != context.target_date or draft.segment not in context.expected_segments:
        raise ValueError("numeric anchor context identity must match draft")
    return scan_anchor_assertions(
        draft.layout.markdown,
        segment=draft.segment,
        available_symbols=tuple(
            anchor.ticker for anchor in context.anchors_by_segment.get(draft.segment, ())
        ),
    )


def _scan_terminal_anchor_assertions_for_layout(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
    layout: PublicDocumentLayout,
) -> tuple[AnchorAssertionFinding, ...]:
    return scan_anchor_assertions(
        layout.markdown,
        segment=draft.segment,
        available_symbols=tuple(
            anchor.ticker for anchor in context.anchors_by_segment.get(draft.segment, ())
        ),
    )


def _scan_terminal_compliance(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
) -> ComplianceReport:
    """Run the existing read-only compliance gate on final layout bytes."""

    if draft.target_date != context.target_date or draft.segment not in context.expected_segments:
        raise ValueError("compliance context identity must match draft")
    return scan_compliance(draft.layout.markdown, draft.segment)


def _derive_public_notification_summary(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
) -> PublicNotificationSummary:
    """Derive the sealed notifier DTO only from terminal layout and E1."""

    raw_conclusion = extract_conclusion(draft.layout.markdown)
    if raw_conclusion is None:
        raise PublicNotificationSummaryError("summary.missing_conclusion")
    event_payload = _event_payload_for_draft(draft, context)
    conclusion = (
        event_plain_text(raw_conclusion)
        if event_payload is not None
        else clean_public_summary_text(raw_conclusion)
    )
    if (
        not conclusion
        or is_unsafe_summary_value(conclusion)
        or first_forbidden_public_evidence(conclusion) is not None
    ):
        raise PublicNotificationSummaryError("summary.invalid_conclusion")

    # u153 / FR-004: Markdown cleanup can expose a public label whose canonical
    # projection grows beyond the already-bounded Markdown value. Bound this
    # derived text only after its original safety checks; never rewrite layout.
    if len(conclusion) > SNIPPET_MAX_CHARS:
        conclusion = bound_summary_snippet(conclusion) or FALLBACK_BY_PREFIX[CONCLUSION_PREFIX]

    watchlist: str | None = None
    raw_watchlist = extract_watchlist_impact(draft.layout.markdown)
    if raw_watchlist is not None and not raw_watchlist.startswith(
        ("관심 목록 미설정", "데이터 수집 부족으로 매칭 판단 보류")
    ):
        watchlist = clean_public_summary_text(raw_watchlist)
        if not watchlist or first_forbidden_public_evidence(watchlist) is not None:
            raise PublicNotificationSummaryError("summary.invalid_watchlist")

    coverage = context.coverage_by_segment[draft.segment]
    events: tuple[PublicEventSummary, ...] = ()
    if event_payload is not None:
        terminal = terminal_events(draft.layout.markdown, event_payload)
        expected_conclusion = (
            terminal[0].first_sentence if terminal else event_empty_message(event_payload)
        )
        if conclusion != expected_conclusion:
            raise PublicNotificationSummaryError("summary.event_mismatch")
        if (
            draft.phase in {"repaired", "validated"}
            and tuple(event.event_id for event in terminal) != draft.surviving_event_ids
        ):
            raise PublicNotificationSummaryError("summary.event_mismatch")
        events = tuple(event.notification_summary() for event in terminal[:3])
    return PublicNotificationSummary(
        segment=draft.segment,
        target_date=draft.target_date,
        conclusion=conclusion,
        coverage_status=coverage.status,
        coverage_label=coverage.status_label,
        watchlist=watchlist,
        events=events,
    )


@dataclass(frozen=True, slots=True)
class _TerminalHardGateSnapshot:
    issue_codes: tuple[str, ...]
    residual_actionable_link_codes: tuple[str, ...]
    notification_summary: PublicNotificationSummary | None

    def __post_init__(self) -> None:
        issue_codes = _canonical_issue_codes(self.issue_codes)
        residual_codes = _canonical_issue_codes(self.residual_actionable_link_codes)
        if not set(residual_codes) <= set(issue_codes):
            raise ValueError("residual actionable link codes must be a subset of issue_codes")
        if not set(residual_codes) <= _SURFACE_LINK_ISSUE_CODES:
            raise ValueError("residual actionable link codes must use registered link codes")
        if issue_codes and self.notification_summary is not None:
            raise ValueError("failing terminal snapshot must not retain notification summary")
        object.__setattr__(self, "issue_codes", issue_codes)
        object.__setattr__(self, "residual_actionable_link_codes", residual_codes)


def _terminal_failure_issue_codes(
    snapshot: _TerminalHardGateSnapshot,
) -> tuple[str, ...]:
    fallback_codes = (
        ("document.fallback_exhausted",) if snapshot.residual_actionable_link_codes else ()
    )
    return _canonical_issue_codes((*snapshot.issue_codes, *fallback_codes))


def _draft_with_layout(
    draft: PublicDocumentDraft,
    layout: PublicDocumentLayout,
) -> PublicDocumentDraft:
    if layout is draft.layout:
        return draft
    return _construct_draft(
        segment=draft.segment,
        target_date=draft.target_date,
        source_briefing=draft.source_briefing,
        layout=layout,
        phase=draft.phase,
        limitation_reasons=draft.limitation_reasons,
        watchpoint_synthesized=draft.watchpoint_synthesized,
        block_outcomes=draft.block_outcomes,
        numeric_containment_outcomes=draft.numeric_containment_outcomes,
        surviving_event_ids=draft.surviving_event_ids,
        numeric_watchpoint_baseline=draft.numeric_watchpoint_baseline,
        watchpoint_companion=draft.watchpoint_companion,
        event_watchpoints=draft.event_watchpoints,
    )


def _collect_terminal_hard_gates(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
    *,
    layout: PublicDocumentLayout | None = None,
) -> _TerminalHardGateSnapshot:
    """Run every existing read-only hard gate without short-circuiting."""

    candidate = draft if layout is None else _draft_with_layout(draft, layout)
    codes = set(_collect_non_surface_hard_gate_codes(candidate, context))
    surface_findings = _find_owned_surface_quality_issues(candidate.layout)
    surface_dispositions = tuple(
        (
            finding,
            _owned_surface_disposition(finding),
        )
        for finding in surface_findings
    )
    codes.update(
        finding.issue.code
        for finding, disposition in surface_dispositions
        if finding.issue.severity == "block" or disposition != "record_warning"
    )
    residual_actionable_link_codes = _canonical_issue_codes(
        tuple(
            finding.issue.code
            for finding, disposition in surface_dispositions
            if finding.issue.code in _SURFACE_LINK_ISSUE_CODES
            and disposition in _RESIDUAL_ACTIONABLE_LINK_DISPOSITIONS
        )
    )
    if candidate.layout.expectation.canonical_preamble_required:
        codes.update(
            preamble_issue_codes(
                candidate.layout.markdown,
                title=(
                    f"# {candidate.target_date.isoformat()} "
                    f"{SEGMENT_LABELS[candidate.segment]} 시황"
                ),
            )
        )
    try:
        validate_first_viewport_summary(candidate.layout.markdown)
    except SummaryQualityError:
        codes.add("summary.first_viewport")
    if not verify_disclaimer(candidate.layout.markdown, candidate.segment):
        codes.add("disclaimer.canonical")
    if not verify_short_disclaimer_first_viewport(candidate.layout.markdown, candidate.segment):
        codes.add("disclaimer.first_viewport")
    notification_summary: PublicNotificationSummary | None = None
    try:
        notification_summary = _derive_public_notification_summary(candidate, context)
    except PublicNotificationSummaryError as exc:
        codes.add(exc.issue_code)
    issue_codes = _canonical_issue_codes(tuple(codes))
    return _TerminalHardGateSnapshot(
        issue_codes=issue_codes,
        residual_actionable_link_codes=residual_actionable_link_codes,
        notification_summary=None if issue_codes else notification_summary,
    )


def _collect_non_surface_hard_gate_codes(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
    *,
    layout: PublicDocumentLayout | None = None,
) -> tuple[str, ...]:
    """Snapshot hard trust findings whose evidence surface repair could erase."""

    candidate = draft if layout is None else _draft_with_layout(draft, layout)
    codes: set[str] = set()
    if _scan_terminal_anchor_assertions(candidate, context):
        codes.add("numeric.anchor_assertion")
    if _scan_terminal_entity_fact_claims(candidate, context):
        codes.add("entity.fact_contradiction")
    try:
        _scan_terminal_compliance(candidate, context)
    except ComplianceLanguageError:
        codes.add("compliance.language")
    event_payload = context.event_payloads_by_segment.get(draft.segment)
    if event_payload is not None:
        codes.update(event_hard_issue_codes(candidate.layout.markdown, event_payload))
        codes.update(event_watchpoint_issue_codes(candidate.layout.markdown, event_payload))
    return _canonical_issue_codes(tuple(codes))


def _validate_repaired_draft(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
) -> PublicDocumentDraft:
    """Run the read-only terminal trust gates and advance to validated."""

    if draft.phase != "repaired":
        raise ValueError("terminal validation requires a repaired draft")
    snapshot = _collect_terminal_hard_gates(draft, context)
    if snapshot.issue_codes:
        raise _SegmentTrustBlockedError(
            phase="validated",
            issue_codes=_terminal_failure_issue_codes(snapshot),
        )
    if snapshot.notification_summary is None:
        raise _FinalizationInvariantError(
            phase="validated",
            issue_code="invariant.notification_summary",
        )
    payload = context.event_payloads_by_segment.get(draft.segment)
    if payload is not None:
        from investo.publisher.event_quality import terminal_event_issue_codes

        event_codes = terminal_event_issue_codes(
            draft.layout.markdown,
            payload=payload,
            notification_summary=snapshot.notification_summary,
            surviving_event_ids=draft.surviving_event_ids,
        )
        if event_codes:
            raise _SegmentTrustBlockedError(phase="validated", issue_codes=event_codes)
        watchpoint_codes = event_watchpoint_issue_codes(
            draft.layout.markdown, payload, surviving_event_ids=draft.surviving_event_ids
        )
        actual_watchpoint_ids = event_watchpoint_ids(draft.layout.markdown)
        source_complete_ids = {
            event.event_id
            for event in terminal_events(
                draft.layout.markdown, payload, surviving_event_ids=draft.surviving_event_ids
            )
            if event.source_locators_complete
        }
        if (
            actual_watchpoint_ids != tuple(point.event_id for point in draft.event_watchpoints)
            or not set(actual_watchpoint_ids) <= source_complete_ids
            or any(
                render_event_watchpoint(point) not in draft.layout.markdown
                for point in draft.event_watchpoints
            )
        ):
            watchpoint_codes = (*watchpoint_codes, "event.watchpoint_mismatch")
        if watchpoint_codes:
            raise _SegmentTrustBlockedError(phase="validated", issue_codes=watchpoint_codes)
    news_consumed = context.news_window_consumptions_by_segment.get(draft.segment, ())
    if news_consumed and context.news_window_plan is not None:
        expected_news = render_news_observation(
            context.news_window_plan,
            segment=draft.segment,
            consumed=news_consumed,
            coverage=context.news_window_coverage,
        )
        if not news_observation_matches(draft.layout.markdown, expected_news):
            raise _SegmentTrustBlockedError(
                phase="validated", issue_codes=("news.window_projection_mismatch",)
            )
    return _transition_draft(
        draft,
        next_phase="validated",
        notification_summary=snapshot.notification_summary,
    )


def _scan_terminal_entity_fact_markdown(
    markdown: str,
    *,
    segment: MarketSegment,
    fact_bundle: VerifiedFactBundle,
    target_date: date,
    entity_observed_at_utc: datetime,
) -> tuple[EntityFactViolation, ...]:
    """Compatibility bridge for the sole pre-I/O terminal entity gate."""

    if fact_bundle.target_date != target_date:
        raise ValueError("entity fact bundle target_date must match terminal input")
    if entity_observed_at_utc.utcoffset() is None:
        raise ValueError("entity observation clock must be timezone-aware")
    return scan_entity_fact_claims(
        markdown,
        fact_bundle,
        target_date,
        entity_observed_at_utc,
        segment=segment,
    )


_DraftFactory = Callable[[Briefing, MarketSegment, PublicDocumentContext], PublicDocumentDraft]
_DraftPhaseHandler = Callable[[PublicDocumentDraft, PublicDocumentContext], PublicDocumentDraft]
_ArtifactIdSelector = Callable[[PublicDocumentDraft, PublicDocumentContext], Sequence[str]]


@dataclass(frozen=True, slots=True)
class _FinalizationPhaseHandlers:
    """Pure collaborators used while the concrete phase algorithms land."""

    assemble: _DraftPhaseHandler
    project: _DraftPhaseHandler
    repair: _DraftPhaseHandler
    validate: _DraftPhaseHandler
    artifact_ids: _ArtifactIdSelector


def _select_surviving_supplement_artifact_ids(
    draft: PublicDocumentDraft,
    context: PublicDocumentContext,
) -> tuple[str, ...]:
    """Join typed E1 supplements to E5 artifacts by owned region identity."""

    regions = {region.region_id: region for region in draft.layout.regions}
    outcomes = {outcome.region_id: outcome for outcome in draft.block_outcomes}
    selected: list[str] = []
    for supplement in context.supplements_by_segment.get(draft.segment, ()):
        region_id = f"{supplement.kind}:{supplement.supplement_id}"
        region = regions.get(region_id)
        if region is None or region.block != supplement.kind:
            raise _FinalizationInvariantError(
                phase="validated",
                issue_code="invariant.supplement_region",
            )
        outcome = outcomes.get(region_id)
        if outcome is not None and outcome.block != supplement.kind:
            raise _FinalizationInvariantError(
                phase="validated",
                issue_code="invariant.supplement_outcome",
            )
        is_empty = region.content_start == region.content_end
        is_omitted = outcome is not None and outcome.disposition == "omitted"
        if is_empty != is_omitted:
            raise _FinalizationInvariantError(
                phase="validated",
                issue_code="invariant.supplement_omission",
            )
        if not is_omitted:
            selected.extend(supplement.artifact_ids)
    return tuple(selected)


class _SegmentTrustBlockedError(Exception):
    """Internal typed signal for one non-degradable segment finding."""

    def __init__(
        self,
        *,
        phase: PublicDocumentPhase,
        issue_codes: Sequence[str],
    ) -> None:
        self.phase = phase
        self.issue_codes = _canonical_issue_codes(issue_codes)
        codes = ",".join(self.issue_codes) if self.issue_codes else "unspecified"
        super().__init__(f"segment trust blocked: phase={phase} codes={codes}")


class _MinimalFallbackRequestError(Exception):
    """Internal domestic numeric-only request for the one stored minimal source."""

    def __init__(self, outcomes: Sequence[NumericContainmentOutcome]) -> None:
        canonical = tuple(outcomes)
        if not canonical:
            raise ValueError("minimal fallback request requires typed outcomes")
        self.outcomes = canonical
        super().__init__("domestic numeric containment requires minimal fallback")


def _minimal_fallback_outcomes(
    layout: PublicDocumentLayout,
    findings: Sequence[AnchorAssertionFinding],
) -> tuple[NumericContainmentOutcome, ...]:
    outcomes: list[NumericContainmentOutcome] = []
    for finding in findings:
        owners = tuple(
            region
            for region in layout.regions
            if finding.start < finding.end
            and region.start <= finding.start
            and finding.end <= region.end
        )
        region_id = owners[0].region_id if len(owners) == 1 else "document:unowned"
        outcomes.append(
            NumericContainmentOutcome(
                target_date=layout.expectation.target_date,
                segment=finding.segment,
                symbol=finding.symbol,
                region_id=region_id,
                line_kind=finding.line_kind,
                action="minimal_fallback",
                issue_codes=("numeric.anchor_assertion",),
                claim_digest=sha256(finding.sentence.encode("utf-8")).hexdigest(),
            )
        )
    return tuple(outcomes)


def _merge_numeric_omission_block_outcomes(
    layout: PublicDocumentLayout,
    block_outcomes: Sequence[PublicBlockOutcome],
    numeric_outcomes: Sequence[NumericContainmentOutcome],
) -> tuple[PublicBlockOutcome, ...]:
    """Mirror numeric optional omissions into the existing E5 artifact witness."""

    omitted_codes: dict[str, set[str]] = {}
    for outcome in numeric_outcomes:
        if outcome.action == "omitted":
            omitted_codes.setdefault(outcome.region_id, set()).update(outcome.issue_codes)
    if not omitted_codes:
        return tuple(block_outcomes)

    regions = {region.region_id: region for region in layout.regions}
    merged = list(block_outcomes)
    positions = {outcome.region_id: index for index, outcome in enumerate(merged)}
    for region in layout.regions:
        codes = omitted_codes.get(region.region_id)
        if codes is None:
            continue
        if region.block not in {"visual", "chart", "carryover", "cause_map"}:
            raise _FinalizationInvariantError(
                phase="repaired",
                issue_code="invariant.numeric_omission_region",
            )
        position = positions.get(region.region_id)
        if position is not None:
            codes.update(merged[position].issue_codes)
        replacement = PublicBlockOutcome(
            region_id=region.region_id,
            block=region.block,
            disposition="omitted",
            issue_codes=tuple(codes),
        )
        if position is None:
            positions[region.region_id] = len(merged)
            merged.append(replacement)
        else:
            merged[position] = replacement
    if set(omitted_codes) - set(regions):
        raise _FinalizationInvariantError(
            phase="repaired",
            issue_code="invariant.numeric_omission_region",
        )
    return tuple(merged)


class _FinalizationInvariantError(ValueError):
    """Internal bounded programmer-invariant failure converted to E8."""

    def __init__(self, *, phase: str, issue_code: str) -> None:
        self.phase = phase
        self.issue_code = issue_code
        super().__init__(f"finalization invariant failed: phase={phase} code={issue_code}")


class PublicNotificationSummaryError(ValueError):
    """Publisher-private bounded terminal-summary validation error."""

    def __init__(self, issue_code: PublicNotificationSummaryIssueCode) -> None:
        if issue_code not in _NOTIFICATION_SUMMARY_ISSUE_CODES:
            raise ValueError("unsupported public notification summary issue code")
        self.issue_code = issue_code
        super().__init__(f"public notification summary invalid: code={issue_code}")


def _assert_phase_result(
    *,
    previous: PublicDocumentDraft,
    result: PublicDocumentDraft,
    expected_phase: PublicDocumentPhase,
) -> None:
    if result.phase != expected_phase:
        raise _FinalizationInvariantError(
            phase=expected_phase,
            issue_code="invariant.phase_transition",
        )
    if result.segment != previous.segment or result.target_date != previous.target_date:
        raise _FinalizationInvariantError(
            phase=expected_phase,
            issue_code="invariant.segment_identity",
        )
    if result.source_briefing is not previous.source_briefing:
        raise _FinalizationInvariantError(
            phase=expected_phase,
            issue_code="invariant.briefing_identity",
        )


def _finalize_segment_skeleton(
    draft: PublicDocumentDraft,
    *,
    context: PublicDocumentContext,
    handlers: _FinalizationPhaseHandlers,
) -> FinalizedPublicDocument:
    """Run one generated draft through the declared pure phase order."""

    if draft.phase != "generated":
        raise _FinalizationInvariantError(
            phase="generated",
            issue_code="invariant.segment_start_phase",
        )
    if draft.target_date != context.target_date or draft.segment not in context.expected_segments:
        raise _FinalizationInvariantError(
            phase="generated",
            issue_code="invariant.segment_identity",
        )
    if draft.segment in context.input_absences:
        raise _FinalizationInvariantError(
            phase="generated",
            issue_code="invariant.absence_conflict",
        )

    current = draft
    phase_handlers: tuple[tuple[PublicDocumentPhase, _DraftPhaseHandler], ...] = (
        ("assembled", handlers.assemble),
        ("projected", handlers.project),
        ("repaired", handlers.repair),
        ("validated", handlers.validate),
    )
    for expected_phase, handler in phase_handlers:
        try:
            result = handler(current, context)
        except _PublicDocumentLayoutError as exc:
            raise _SegmentTrustBlockedError(
                phase=expected_phase,
                issue_codes=(exc.issue_code.replace(":", "."),),
            ) from exc
        _assert_phase_result(
            previous=current,
            result=result,
            expected_phase=expected_phase,
        )
        current = result

    artifact_ids = _select_surviving_supplement_artifact_ids(current, context)
    handler_artifact_ids = tuple(handlers.artifact_ids(current, context))
    if handler_artifact_ids != artifact_ids:
        raise _FinalizationInvariantError(
            phase="validated",
            issue_code="invariant.artifact_selection",
        )
    known_artifacts = {
        artifact.artifact_id
        for artifact in context.staged_artifacts_by_segment.get(draft.segment, ())
    }
    if not set(artifact_ids) <= known_artifacts:
        raise _FinalizationInvariantError(
            phase="validated",
            issue_code="invariant.artifact_selection",
        )
    event_payload = context.event_payloads_by_segment.get(current.segment)
    identities = (
        tuple(
            EventIdentityReceipt(
                event_id=event.event_id,
                event_key_hash=event.event_key_hash,
                semantic_key_hash=event.semantic_key_hash,
                effective_date=event.effective_date,
                official_key_hashes=event.official_key_hashes,
                document_aliases=event.document_aliases,
                revision_hashes=event.revision_hashes,
                fact_hashes=event.fact_hashes,
                published_at=context.entity_observed_at_utc,
            )
            for event in event_payload.plan.selected
            if event.event_id in current.surviving_event_ids
        )
        if event_payload is not None
        else ()
    )
    event_seal_options: _EventSealOptions = (
        {"event_identity_receipts": identities} if identities else {}
    )
    news_consumed = context.news_window_consumptions_by_segment.get(current.segment, ())
    if news_consumed:
        digest = sha256(current.layout.markdown.encode("utf-8")).hexdigest()
        event_seal_options["news_window_consumptions"] = tuple(
            replace(receipt, phase="sealed", sealed_markdown_sha256=digest)
            for receipt in news_consumed
        )
    return _seal_document(current, staged_artifact_ids=artifact_ids, **event_seal_options)


def _context_for_active_segments(
    context: PublicDocumentContext,
    active_segments: tuple[MarketSegment, ...],
) -> PublicDocumentContext:
    """Return the immutable context for one survivor pass.

    ``None`` is an exact compatibility branch: the neutral redecision owner is
    not called and thesis/cause producers continue to receive ``None``.
    """

    if context.bundle_context is None:
        return replace(context, active_segments=active_segments)
    return replace(
        context,
        active_segments=active_segments,
        bundle_context=redecide_daily_thesis_for_active_segments(
            context.bundle_context,
            active_segments,
        ),
    )


def _context_for_minimal_segment(
    context: PublicDocumentContext,
    segment: MarketSegment,
) -> PublicDocumentContext:
    """Strip every semantic/artifact input that could recreate a bad claim."""

    return replace(
        context,
        anchors_by_segment={
            key: value for key, value in context.anchors_by_segment.items() if key != segment
        },
        items_by_segment={
            key: value for key, value in context.items_by_segment.items() if key != segment
        },
        bundle_context=None,
        fact_bundle=VerifiedFactBundle(target_date=context.target_date),
        supplements_by_segment={
            key: value for key, value in context.supplements_by_segment.items() if key != segment
        },
        staged_artifacts_by_segment={
            key: value
            for key, value in context.staged_artifacts_by_segment.items()
            if key != segment
        },
        event_payloads_by_segment={
            key: value for key, value in context.event_payloads_by_segment.items() if key != segment
        },
        news_window_consumptions_by_segment={
            key: value
            for key, value in context.news_window_consumptions_by_segment.items()
            if key != segment
        },
    )


def _attach_numeric_containment_outcomes(
    draft: PublicDocumentDraft,
    outcomes: Sequence[NumericContainmentOutcome],
) -> PublicDocumentDraft:
    if draft.phase != "generated" or draft.numeric_containment_outcomes:
        raise ValueError("minimal outcomes attach only to a clean generated draft")
    return _construct_draft(
        segment=draft.segment,
        target_date=draft.target_date,
        source_briefing=draft.source_briefing,
        layout=draft.layout,
        phase=draft.phase,
        limitation_reasons=draft.limitation_reasons,
        watchpoint_synthesized=draft.watchpoint_synthesized,
        block_outcomes=draft.block_outcomes,
        numeric_containment_outcomes=outcomes,
    )


def _validate_cross_segment_thesis_inputs(
    briefings: Mapping[MarketSegment, Briefing],
    *,
    active_segments: tuple[MarketSegment, ...],
    context: PublicDocumentContext,
) -> None:
    """Validate survivor-scoped thesis state before any draft is assembled."""

    if any(segment not in briefings for segment in active_segments):
        raise _FinalizationInvariantError(
            phase="fixed_point",
            issue_code="invariant.active_briefing",
        )
    bundle_context = context.bundle_context
    if bundle_context is None:
        return
    active_set = set(active_segments)
    decision = bundle_context.daily_thesis_decision
    signal_segments = {signal.segment for signal in bundle_context.daily_thesis_signals}
    if (
        bundle_context.target_kst_date != context.target_date
        or not signal_segments <= active_set
        or not set(decision.supporting_segments) <= active_set
    ):
        raise _FinalizationInvariantError(
            phase="fixed_point",
            issue_code="invariant.daily_thesis_context",
        )
    expected_line_segments = set() if decision.mode == "omit" else active_set
    if set(decision.per_segment_lines) != expected_line_segments:
        raise _FinalizationInvariantError(
            phase="fixed_point",
            issue_code="invariant.daily_thesis_context",
        )
    try:
        assert_distinct_daily_thesis_lines(
            {
                segment: render_daily_thesis_line(decision, segment=segment)
                for segment in active_segments
            }
        )
    except DailyThesisConsistencyError as exc:
        raise _FinalizationInvariantError(
            phase="fixed_point",
            issue_code="invariant.daily_thesis_distinctness",
        ) from exc


def _finalize_bundle_skeleton(
    briefings: Mapping[MarketSegment, Briefing],
    *,
    context: PublicDocumentContext,
    draft_factory: _DraftFactory,
    handlers: _FinalizationPhaseHandlers,
) -> FinalizedPublicBundle:
    """Run the bounded active-survivor fixed point from original inputs."""

    expected_generated = set(context.expected_segments) - set(context.input_absences)
    if set(briefings) != expected_generated:
        raise PublicDocumentFinalizationError(
            target_date=context.target_date,
            segment=None,
            phase="input",
            issue_codes=("input.briefing_keys",),
        )
    if any(briefing.target_date != context.target_date for briefing in briefings.values()):
        raise PublicDocumentFinalizationError(
            target_date=context.target_date,
            segment=None,
            phase="input",
            issue_codes=("input.target_date",),
        )

    blocked: dict[MarketSegment, tuple[str, ...]] = {}
    minimal_source_by_segment: dict[MarketSegment, Briefing] = {}
    minimal_outcomes_by_segment: dict[MarketSegment, tuple[NumericContainmentOutcome, ...]] = {}
    attempted_minimal_segments: set[MarketSegment] = set()
    max_passes = len(context.expected_segments) * 2
    for _pass_index in range(max_passes):
        active = tuple(
            segment
            for segment in context.expected_segments
            if segment in briefings and segment not in blocked
        )
        if not active:
            break
        try:
            active_context = _context_for_active_segments(context, active)
            _validate_cross_segment_thesis_inputs(
                briefings,
                active_segments=active,
                context=active_context,
            )
        except _FinalizationInvariantError as exc:
            raise PublicDocumentFinalizationError(
                target_date=context.target_date,
                segment=None,
                phase=exc.phase,
                issue_codes=(exc.issue_code,),
                cause=exc,
            ) from exc

        documents: list[FinalizedPublicDocument] = []
        newly_blocked: dict[MarketSegment, tuple[str, ...]] = {}
        minimal_requested = False
        for segment in active:
            briefing = minimal_source_by_segment.get(segment, briefings[segment])
            segment_context = (
                _context_for_minimal_segment(active_context, segment)
                if segment in minimal_source_by_segment
                else active_context
            )
            try:
                draft = draft_factory(briefing, segment, segment_context)
                if (
                    draft.phase != "generated"
                    or draft.segment != segment
                    or draft.target_date != context.target_date
                    or draft.source_briefing is not briefing
                ):
                    raise _FinalizationInvariantError(
                        phase="generated",
                        issue_code="invariant.draft_factory",
                    )
                if segment in minimal_source_by_segment:
                    draft = _attach_numeric_containment_outcomes(
                        draft,
                        minimal_outcomes_by_segment[segment],
                    )
                document = _finalize_segment_skeleton(
                    draft,
                    context=segment_context,
                    handlers=handlers,
                )
            except _MinimalFallbackRequestError as exc:
                if segment != DOMESTIC_EQUITY or segment in attempted_minimal_segments:
                    newly_blocked[segment] = (
                        "numeric.anchor_assertion",
                        "numeric.fallback_exhausted",
                    )
                    continue
                attempted_minimal_segments.add(segment)
                minimal_source_by_segment[segment] = build_data_limited_briefing(
                    context.target_date,
                    segment,
                )
                minimal_outcomes_by_segment[segment] = exc.outcomes
                minimal_requested = True
                continue
            except _SegmentTrustBlockedError as exc:
                newly_blocked[segment] = (
                    _canonical_issue_codes(
                        (
                            *exc.issue_codes,
                            "numeric.anchor_assertion",
                            "numeric.fallback_exhausted",
                        )
                    )
                    if segment in minimal_source_by_segment
                    else exc.issue_codes
                )
                continue
            except _FinalizationInvariantError as exc:
                raise PublicDocumentFinalizationError(
                    target_date=context.target_date,
                    segment=segment,
                    phase=exc.phase,
                    issue_codes=(exc.issue_code,),
                    cause=exc,
                ) from exc
            except ValueError as exc:
                raise PublicDocumentFinalizationError(
                    target_date=context.target_date,
                    segment=segment,
                    phase="bundle",
                    issue_codes=("invariant.phase_handler",),
                    cause=exc,
                ) from exc
            except Exception as exc:
                raise PublicDocumentFinalizationError(
                    target_date=context.target_date,
                    segment=segment,
                    phase="bundle",
                    issue_codes=("invariant.phase_handler_exception",),
                    cause=exc,
                ) from exc
            documents.append(document)

        if newly_blocked:
            blocked.update(newly_blocked)
            if not any(segment in briefings and segment not in blocked for segment in active):
                break
        if minimal_requested or newly_blocked:
            continue

        document_by_segment = {document.segment: document for document in documents}
        outcome_values: list[SegmentFinalizationOutcome] = []
        for segment in context.expected_segments:
            if segment in context.input_absences:
                outcome_values.append(
                    SegmentFinalizationOutcome(
                        segment=segment,
                        state="generation_absent",
                        issue_codes=("generation.failed",),
                    )
                )
                continue
            if segment in blocked:
                outcome_values.append(
                    SegmentFinalizationOutcome(
                        segment=segment,
                        state="trust_blocked",
                        issue_codes=blocked[segment],
                    )
                )
                continue
            document = document_by_segment[segment]
            numeric_outcomes = document.numeric_containment_outcomes
            issue_codes = tuple(
                sorted({code for outcome in numeric_outcomes for code in outcome.issue_codes})
            )
            outcome_values.append(
                SegmentFinalizationOutcome(
                    segment=segment,
                    state="finalized_degraded" if numeric_outcomes else "finalized",
                    issue_codes=issue_codes,
                    numeric_containment_outcomes=numeric_outcomes,
                )
            )
        outcomes = tuple(outcome_values)
        try:
            return _build_finalized_bundle(
                context,
                documents=documents,
                segment_outcomes=outcomes,
            )
        except ValueError as exc:
            raise PublicDocumentFinalizationError(
                target_date=context.target_date,
                segment=None,
                phase="bundle",
                issue_codes=("invariant.bundle_factory",),
                cause=exc,
            ) from exc

    all_codes = (
        *(("generation.failed",) if context.input_absences else ()),
        *(code for codes in blocked.values() for code in codes),
        "bundle.zero_survivors"
        if len(blocked) == len(briefings)
        else "document.survivor_fixed_point_exhausted",
    )
    raise PublicDocumentFinalizationError(
        target_date=context.target_date,
        segment=None,
        phase="bundle" if len(blocked) == len(briefings) else "fixed_point",
        issue_codes=all_codes,
        blocked_issue_codes_by_segment=blocked,
    )


def finalize_public_bundle(
    briefings: Mapping[MarketSegment, Briefing | EventEditionDraft],
    *,
    context: PublicDocumentContext,
) -> FinalizedPublicBundle:
    """Pure default generated-draft to sealed-bundle transition."""

    handlers = _FinalizationPhaseHandlers(
        assemble=_assemble_phase_one_reader_draft,
        project=_project_assembled_draft,
        repair=_repair_projected_draft,
        validate=_validate_repaired_draft,
        artifact_ids=_select_surviving_supplement_artifact_ids,
    )
    if any(isinstance(value, EventEditionDraft) for value in briefings.values()):
        return _finalize_variant_bundle(briefings, context=context, handlers=handlers)
    legacy = {segment: value for segment, value in briefings.items() if isinstance(value, Briefing)}
    return _finalize_bundle_skeleton(
        legacy,
        context=context,
        draft_factory=_default_draft_factory,
        handlers=handlers,
    )


def _seal_native_document(
    draft: EventEditionDraft,
    context: PublicDocumentContext,
) -> FinalizedPublicDocument:
    """Native branch of the sole finalizer: original gates → projection → seal."""
    from investo._internal.event_context import ContextEvidenceError
    from investo._internal.event_identity import EventIdentityError, canonical_event_binding
    from investo._internal.event_v3_contract import (
        EventEditionValidationError,
        usable_digest,
        validate_event_edition,
    )
    from investo.models.event_evidence import (
        event_digest,
        evidence_document_from_item,
        make_event_context_document,
    )
    from investo.models.event_identity import FactSlotReceipt, OccurrenceAlias
    from investo.publisher.event_edition import (
        edition_regions,
        project_event_edition,
        render_event_edition,
    )

    try:
        draft = EventEditionDraft.model_validate(draft.model_dump())
    except ValueError:
        raise _SegmentTrustBlockedError(
            phase="generated", issue_codes=("edition.schema_invalid",)
        ) from None
    if draft.target_date != context.target_date or draft.segment not in context.expected_segments:
        raise _FinalizationInvariantError(
            phase="generated", issue_code="invariant.segment_identity"
        )
    expected_documents = {
        (doc.document_id, doc.revision_id): doc
        for item in context.items_by_segment.get(draft.segment, ())
        for doc in (
            make_event_context_document(
                evidence_document_from_item(item, received_at=context.entity_observed_at_utc),
                metadata=item.raw_metadata,
                item=item,
                article_passages=draft.content_contract_version == 2,
            ),
        )
    }
    if any(
        expected_documents.get((doc.document_id, doc.revision_id)) != doc for doc in draft.documents
    ):
        raise _SegmentTrustBlockedError(phase="generated", issue_codes=("event.evidence_invalid",))
    if draft.market_reference.anchors != context.anchors_by_segment.get(draft.segment, ()):
        raise _SegmentTrustBlockedError(
            phase="generated", issue_codes=("numeric.anchor_assertion",)
        )
    from investo._internal.market_reference import source_market_reference

    reference = source_market_reference(
        context.items_by_segment.get(draft.segment, ()),
        anchors=draft.market_reference.anchors,
        segment=draft.segment,
        target_date=draft.target_date,
        observed_at=context.entity_observed_at_utc,
    )
    # These deterministic source data are not LLM claims or article evidence.
    # Overwrite every generated supplement; the finalizer owns this panel.
    draft = draft.model_copy(update={"market_reference": reference})
    if draft.visual_inputs != context.event_visual_inputs_by_segment.get(draft.segment, ()):
        raise _SegmentTrustBlockedError(phase="generated", issue_codes=("event.asset_unbound",))
    artifacts = {
        a.artifact_id: a for a in context.staged_artifacts_by_segment.get(draft.segment, ())
    }
    for visual in draft.visual_inputs:
        article = next((a for a in draft.articles if a.event_id == visual.event_id), None)
        if (
            article is None
            or not visual.relative_path.startswith(draft.target_date.isoformat() + ".assets/")
            or visual.fact_ids != article.fact_ids
            or not set(visual.source_refs) <= set(article.source_refs)
        ):
            raise _SegmentTrustBlockedError(phase="generated", issue_codes=("event.asset_unbound",))
        paths = (
            visual.relative_path,
            visual.dark_relative_path,
            visual.relative_path + ".json",
        )
        for artifact_id, href in zip(visual.artifact_ids, paths, strict=True):
            artifact = artifacts.get(artifact_id)
            expected_asset_path = (
                f"{draft.segment}/{draft.target_date.year}/{draft.target_date.month:02d}/{href}"
            )
            if (
                artifact is None
                or artifact.relative_public_path.as_posix() != expected_asset_path
                or artifact.kind != "visual"
            ):
                raise _SegmentTrustBlockedError(
                    phase="generated", issue_codes=("event.asset_unbound",)
                )
    dates = {anchor.trading_date for anchor in draft.market_reference.anchors}
    if draft.price_reference_date != (
        next(iter(dates)) if len(dates) == 1 and None not in dates else None
    ):
        raise _SegmentTrustBlockedError(
            phase="generated", issue_codes=("edition.price_time_invalid",)
        )
    from investo.models.event_document import EditionNewsWindow

    windows = context.news_window_consumptions_by_segment.get(draft.segment, ())
    expected_window = (
        EditionNewsWindow(
            start_utc=min(r.requested_start for r in windows),
            end_utc=max(r.end_utc for r in windows),
        )
        if windows
        else None
    )
    if draft.news_window != expected_window:
        raise _SegmentTrustBlockedError(
            phase="generated", issue_codes=("edition.news_window_invalid",)
        )
    try:
        from investo._internal.event_asset_impact import match_event_assets

        if draft.asset_impacts != match_event_assets(
            draft,
            context.event_asset_terms_by_segment.get(draft.segment, ()),
        ):
            raise EventEditionValidationError("event.asset_unbound")
        from investo.publisher.watchpoint_matrix import (
            WatchpointValuePayload,
            native_numeric_watchpoints,
        )

        allowed_numeric = native_numeric_watchpoints(
            WatchpointValuePayload.from_inputs(
                draft.segment,
                anchors=context.anchors_by_segment.get(draft.segment, ()),
                items=context.items_by_segment.get(draft.segment, ()),
            )
        )
        if any(
            f.numeric_values not in allowed_numeric
            for f in draft.follow_ups
            if isinstance(f, NumericFollowUpEntry)
        ):
            raise EventEditionValidationError("event.follow_up_unbound")
        validate_event_edition(
            draft,
            observed_at=context.entity_observed_at_utc,
            story_baseline=context.story_baselines.get(draft.segment, ()),
        )
        for plan, binding in zip(draft.editorial_plan.events, draft.bindings, strict=True):
            if (
                canonical_event_binding(
                    plan.source_event,
                    draft.documents,
                    context.canonical_event_baselines.get(draft.segment, ()),
                    observed_at=context.entity_observed_at_utc,
                    baseline_available=context.canonical_baseline_available.get(
                        draft.segment, True
                    ),
                )
                != binding
            ):
                raise EventEditionValidationError("event.identity_mismatch")
        from investo._internal.event_story import propose_story
        from investo.models.event_story import story_record_hash

        for proposal in draft.story_proposals:
            story_plan = next(
                (p for p in draft.editorial_plan.events if p.event_id in proposal.event_ids), None
            )
            story_binding = next(
                (b for b in draft.bindings if b.identity.event_id in proposal.event_ids), None
            )
            if story_plan is None or story_binding is None:
                raise EventEditionValidationError("event.follow_up_unbound")
            expected = propose_story(
                story_binding,
                story_plan.source_event,
                draft.documents,
                context.story_baselines.get(draft.segment, ()),
                segment=draft.segment,
                observed_at=context.entity_observed_at_utc,
            )
            if expected.proposed_delta != proposal:
                raise EventEditionValidationError("event.follow_up_unbound")
            prior = next(
                (
                    r
                    for r in context.story_baselines.get(draft.segment, ())
                    if r.story_id == proposal.story_id
                ),
                None,
            )
            if proposal.prior_record_hash != (story_record_hash(prior) if prior else None):
                raise EventEditionValidationError("event.follow_up_unbound")
    except (ContextEvidenceError, EventIdentityError, EventEditionValidationError) as exc:
        code = exc.rule_code if isinstance(exc, ContextEvidenceError) else exc.code
        raise _SegmentTrustBlockedError(phase="generated", issue_codes=(code,)) from None
    original = render_event_edition(draft, retain_invalid_digests=True, for_validation=True)

    def hard_codes(markdown: str) -> tuple[str, ...]:
        codes = set()
        if scan_anchor_assertions(
            markdown,
            segment=draft.segment,
            available_symbols=tuple(a.ticker for a in draft.market_reference.anchors),
        ):
            codes.add("numeric.anchor_assertion")
        if _scan_terminal_entity_fact_markdown(
            markdown,
            segment=draft.segment,
            fact_bundle=context.fact_bundle,
            target_date=context.target_date,
            entity_observed_at_utc=context.entity_observed_at_utc,
        ):
            codes.add("entity.fact_contradiction")
        try:
            scan_compliance(markdown, draft.segment)
        except ComplianceLanguageError:
            codes.add("compliance.language")
        if not verify_disclaimer(markdown, draft.segment):
            codes.add("disclaimer.canonical")
        if not verify_event_disclaimer_footer(markdown, draft.segment):
            codes.add("disclaimer.footer")
        return tuple(sorted(codes))

    original_codes = hard_codes(original)
    numeric_outcomes: tuple[NumericContainmentOutcome, ...] = ()
    if original_codes == ("numeric.anchor_assertion",) and draft.segment == DOMESTIC_EQUITY:
        from investo.publisher.numeric_containment import contain_event_numeric_context

        contained = contain_event_numeric_context(
            draft,
            original,
            scan_anchor_assertions(
                original,
                segment=draft.segment,
                available_symbols=tuple(a.ticker for a in draft.market_reference.anchors),
            ),
        )
        if contained is not None:
            draft, numeric_outcomes = contained
            draft = draft.model_copy(
                update={
                    "asset_impacts": match_event_assets(
                        draft,
                        context.event_asset_terms_by_segment.get(draft.segment, ()),
                    )
                }
            )
            original_codes = hard_codes(
                render_event_edition(draft, retain_invalid_digests=True, for_validation=True)
            )
    if original_codes:
        raise _SegmentTrustBlockedError(phase="assembled", issue_codes=original_codes)
    try:
        validate_event_edition(
            draft,
            observed_at=context.entity_observed_at_utc,
            story_baseline=context.story_baselines.get(draft.segment, ()),
        )
    except (EventEditionValidationError, ValueError):
        raise _SegmentTrustBlockedError(
            phase="validated", issue_codes=("event.evidence_invalid",)
        ) from None
    markdown = render_event_edition(draft)
    edition_regions(markdown, draft)
    terminal_codes = hard_codes(markdown)
    if terminal_codes:
        raise _SegmentTrustBlockedError(phase="validated", issue_codes=terminal_codes)
    visible_story_ids = {
        f.story_id for f in draft.follow_ups if not isinstance(f, NumericFollowUpEntry)
    }
    story_deltas = tuple(
        StoryPublicationDelta(
            story_id=p.story_id,
            segment=p.segment,
            next_state=p.next_record.latest_state,
            prior_state=next(
                (
                    r.latest_state
                    for r in context.story_baselines.get(draft.segment, ())
                    if r.story_id == p.story_id
                ),
                None,
            ),
            event_ids=p.event_ids,
            fact_ids=p.fact_ids,
            prior_record_hash=p.prior_record_hash,
            next_record=p.next_record,
            next_record_hash=p.next_record_hash,
            source_receipts=p.next_record.source_refs,
            observed_clock=p.observed_clock,
            disposition=p.next_record.disposition,
        )
        for p in draft.story_proposals
        if p.story_id in visible_story_ids
        and set(p.event_ids) <= {p.event_id for p in draft.editorial_plan.events}
        and set(p.fact_ids)
        <= (
            {f for a in draft.articles for f in a.fact_ids}
            | {f for r in draft.reference_panels for f in r.fact_ids}
        )
    )
    view = project_event_edition(draft, markdown, story_deltas=story_deltas)
    sealed = object.__new__(FinalizedPublicDocument)
    values: dict[str, object] = {
        "segment": draft.segment,
        "target_date": draft.target_date,
        "payload": view,
        "markdown_sha256": view.edition.markdown_sha256,
        "staged_artifact_ids": tuple(a for v in draft.visual_inputs for a in v.artifact_ids),
        "notification_summary": EventNotificationSummaryV3(view.edition),
        "block_outcomes": (),
        "numeric_containment_outcomes": numeric_outcomes,
        "surviving_event_ids": tuple(a.event_id for a in draft.articles),
        "event_identity_receipts": (),
        "watchpoint_synthesized": 0,
        "watchpoint_companion": None,
        "warnings": ("event.digest_omitted",)
        if any(not usable_digest(d.text) for d in draft.digests)
        else (),
        "story_publication_deltas": story_deltas,
        "news_window_consumptions": tuple(
            replace(receipt, phase="sealed", sealed_markdown_sha256=view.edition.markdown_sha256)
            for receipt in context.news_window_consumptions_by_segment.get(draft.segment, ())
        ),
    }
    receipts = []
    for plan, binding in zip(draft.editorial_plan.events, draft.bindings, strict=True):
        identity = binding.identity
        periods = tuple(
            sorted(
                {
                    str(draft.documents[i - 1].time.reference_period.value)
                    for i in plan.source_event.item_ids
                    if draft.documents[i - 1].time.reference_period.value is not None
                }
            )
        )
        aliases = {
            OccurrenceAlias(
                key_hash=event_digest(
                    "raw-occurrence-v3",
                    doc_id,
                    identity.canonical_tuple_hash,
                    plan.source_event.timing,
                    periods,
                ),
                basis="raw_document",
                stage=identity.occurrence_stage,
            )
            for doc_id in identity.document_aliases
        }
        aliases.add(
            OccurrenceAlias(
                key_hash=identity.occurrence_key_hash,
                basis=identity.occurrence_basis,
                stage=identity.occurrence_stage,
            )
        )
        receipts.append(
            CanonicalEventReceipt(
                event_id=identity.event_id,
                event_key_hash=identity.event_key_hash,
                occurrence_key_hash=identity.occurrence_key_hash,
                canonical_tuple_hash=identity.canonical_tuple_hash,
                occurrence_aliases=tuple(
                    sorted(aliases, key=lambda a: (a.key_hash, a.basis, a.stage))
                ),
                entity_ids=tuple(sorted({e.entity.entity_id for e in binding.entities})),
                event_kind=identity.event_kind,
                document_aliases=identity.document_aliases,
                revision_hashes=tuple(
                    sorted({draft.documents[i - 1].revision_id for i in plan.source_event.item_ids})
                ),
                cumulative_fact_hashes=tuple(sorted(f.fact_id for f in binding.facts)),
                fact_slots=tuple(
                    FactSlotReceipt(
                        slot_key_hash=f.canonical.slot_key_hash,
                        fact_hash=f.fact_id,
                        status=f.canonical.status,
                    )
                    for f in binding.facts
                ),
                supersession_pairs=binding.delta.correction_pairs,
                first_published_at=context.entity_observed_at_utc,
                last_evidence_at=context.entity_observed_at_utc,
            )
        )
    values["canonical_event_receipts"] = tuple(receipts)
    for name, value in values.items():
        object.__setattr__(sealed, name, value)
    return sealed


def _finalize_variant_bundle(
    drafts: Mapping[MarketSegment, Briefing | EventEditionDraft],
    *,
    context: PublicDocumentContext,
    handlers: _FinalizationPhaseHandlers,
) -> FinalizedPublicBundle:
    if set(drafts) != set(context.expected_segments) - set(context.input_absences):
        raise PublicDocumentFinalizationError(
            target_date=context.target_date,
            segment=None,
            phase="input",
            issue_codes=("input.briefing_keys",),
        )
    blocked: dict[MarketSegment, tuple[str, ...]] = {}
    documents: list[FinalizedPublicDocument] = []
    for _ in range(len(drafts) + 1):
        active = tuple(s for s in context.expected_segments if s in drafts and s not in blocked)
        if not active:
            break
        active_context = _context_for_active_segments(context, active)
        documents = []
        newly_blocked = {}
        for segment in active:
            value = drafts[segment]
            try:
                document = (
                    _seal_native_document(value, active_context)
                    if isinstance(value, EventEditionDraft)
                    else _finalize_segment_skeleton(
                        _default_draft_factory(value, segment, active_context),
                        context=active_context,
                        handlers=handlers,
                    )
                )
                documents.append(document)
            except _SegmentTrustBlockedError as exc:
                newly_blocked[segment] = exc.issue_codes
        if not newly_blocked:
            outcomes = tuple(
                SegmentFinalizationOutcome(
                    segment=s, state="generation_absent", issue_codes=("generation.failed",)
                )
                if s in context.input_absences
                else SegmentFinalizationOutcome(
                    segment=s, state="trust_blocked", issue_codes=blocked[s]
                )
                if s in blocked
                else SegmentFinalizationOutcome(
                    segment=s,
                    state="finalized_degraded"
                    if (
                        witnesses := next(
                            d.numeric_containment_outcomes for d in documents if d.segment == s
                        )
                    )
                    else "finalized",
                    issue_codes=("numeric.anchor_assertion",) if witnesses else (),
                    numeric_containment_outcomes=witnesses,
                )
                for s in context.expected_segments
            )
            return _build_finalized_bundle(context, documents=documents, segment_outcomes=outcomes)
        blocked.update(newly_blocked)
    raise PublicDocumentFinalizationError(
        target_date=context.target_date,
        segment=None,
        phase="bundle",
        issue_codes=(
            "bundle.zero_survivors",
            *(code for codes in blocked.values() for code in codes),
        ),
        blocked_issue_codes_by_segment=blocked,
    )


@dataclass(frozen=True, slots=True, init=False)
class FinalizedPublicDocument:
    segment: MarketSegment
    target_date: date
    payload: Briefing | PublicEditionView
    markdown_sha256: str
    staged_artifact_ids: tuple[str, ...]
    notification_summary: TerminalNotificationSummary
    block_outcomes: tuple[PublicBlockOutcome, ...]
    numeric_containment_outcomes: tuple[NumericContainmentOutcome, ...]
    surviving_event_ids: tuple[str, ...] = ()
    event_identity_receipts: tuple[EventIdentityReceipt, ...] = ()
    news_window_consumptions: tuple[NewsWindowConsumption, ...] = ()
    watchpoint_synthesized: int = 0
    watchpoint_companion: CompanionOutcome | None = None
    warnings: tuple[str, ...] = ()
    canonical_event_receipts: tuple[CanonicalEventReceipt, ...] = ()
    story_publication_deltas: tuple[StoryPublicationDelta, ...] = ()

    @property
    def briefing(self) -> Briefing:
        if not isinstance(self.payload, Briefing):
            raise TypeError("native sealed document has no legacy Briefing")
        return self.payload

    @property
    def rendered_markdown(self) -> str:
        return self.payload.rendered_markdown

    @property
    def edition_view(self) -> PublicEditionView | None:
        return self.payload if isinstance(self.payload, PublicEditionView) else None

    def __new__(cls) -> Self:
        raise TypeError("FinalizedPublicDocument is created only by the seal factory")


class _EventSealOptions(TypedDict, total=False):
    event_identity_receipts: tuple[EventIdentityReceipt, ...]
    news_window_consumptions: tuple[NewsWindowConsumption, ...]


def _seal_document(
    draft: PublicDocumentDraft,
    *,
    staged_artifact_ids: Sequence[str] = (),
    warnings: Sequence[str] = (),
    event_identity_receipts: Sequence[EventIdentityReceipt] = (),
    news_window_consumptions: Sequence[NewsWindowConsumption] = (),
) -> FinalizedPublicDocument:
    """Construct E5 from a validated draft; never performs I/O."""

    if (
        draft.phase != "validated"
        or draft.notification_summary is None
        or draft._validation_witness is not _VALIDATED_DRAFT_WITNESS
    ):
        raise ValueError("only a validated draft can be sealed")
    artifact_ids = tuple(staged_artifact_ids)
    _require_unique(artifact_ids, field_name="staged_artifact_ids")
    for artifact_id in artifact_ids:
        _require_identifier(artifact_id, field_name="artifact_id")
    canonical_warnings = tuple(dict.fromkeys(warnings))
    identities = tuple(event_identity_receipts)
    if tuple(receipt.event_id for receipt in identities) != draft.surviving_event_ids:
        raise ValueError("sealed event identities must match validated survivors")
    final_briefing = draft.source_briefing.model_copy(
        update={
            "rendered_markdown": draft.layout.markdown,
            **(
                {"today_watch": draft.numeric_watchpoint_baseline.content}
                if draft.numeric_watchpoint_baseline is not None
                and draft.numeric_watchpoint_baseline.content.strip()
                and draft.watchpoint_companion is not None
                and draft.watchpoint_companion.event_attempted > 0
                else {}
            ),
        }
    )
    digest = sha256(draft.layout.markdown.encode("utf-8")).hexdigest()
    news_receipts = tuple(news_window_consumptions)
    if any(
        receipt.phase != "sealed"
        or receipt.segment != draft.segment
        or receipt.sealed_markdown_sha256 != digest
        for receipt in news_receipts
    ):
        raise ValueError("sealed news consumption must match terminal document")
    sealed = object.__new__(FinalizedPublicDocument)
    object.__setattr__(sealed, "segment", draft.segment)
    object.__setattr__(sealed, "target_date", draft.target_date)
    object.__setattr__(sealed, "payload", final_briefing)
    object.__setattr__(sealed, "markdown_sha256", digest)
    object.__setattr__(sealed, "staged_artifact_ids", artifact_ids)
    object.__setattr__(sealed, "notification_summary", draft.notification_summary)
    object.__setattr__(sealed, "surviving_event_ids", draft.surviving_event_ids)
    object.__setattr__(sealed, "event_identity_receipts", identities)
    object.__setattr__(sealed, "news_window_consumptions", news_receipts)
    object.__setattr__(sealed, "block_outcomes", draft.block_outcomes)
    object.__setattr__(
        sealed,
        "numeric_containment_outcomes",
        draft.numeric_containment_outcomes,
    )
    object.__setattr__(sealed, "watchpoint_synthesized", draft.watchpoint_synthesized)
    object.__setattr__(sealed, "watchpoint_companion", draft.watchpoint_companion)
    object.__setattr__(sealed, "warnings", canonical_warnings)
    object.__setattr__(sealed, "canonical_event_receipts", ())
    object.__setattr__(sealed, "story_publication_deltas", ())
    return sealed


@dataclass(frozen=True, slots=True, init=False)
class FinalizedPublicBundle:
    target_date: date
    documents: tuple[FinalizedPublicDocument, ...]
    expected_segments: tuple[MarketSegment, ...]
    segment_outcomes: tuple[SegmentFinalizationOutcome, ...]
    promotion_manifest: tuple[StagedArtifact, ...] = ()

    def __new__(cls) -> Self:
        raise TypeError("FinalizedPublicBundle is created only by the bundle factory")


def _build_finalized_bundle(
    context: PublicDocumentContext,
    *,
    documents: Sequence[FinalizedPublicDocument],
    segment_outcomes: Sequence[SegmentFinalizationOutcome],
) -> FinalizedPublicBundle:
    return _bundle_from_documents(
        target_date=context.target_date,
        expected=context.expected_segments,
        input_absences=context.input_absences,
        staged_artifacts=context.staged_artifacts_by_segment,
        documents=documents,
        segment_outcomes=segment_outcomes,
    )


def combine_sealed_market_bundles(
    bundles: Sequence[FinalizedPublicBundle],
    *,
    target_date: date,
    expected: tuple[MarketSegment, ...],
) -> FinalizedPublicBundle:
    """Combine already-sealed independent market editions for one atomic publication."""
    if not expected or expected != tuple(s for s in _CANONICAL_SEGMENT_ORDER if s in expected):
        raise ValueError("expected markets must be unique and in canonical order")
    for market, bundle in zip(expected, bundles, strict=True):
        if (
            bundle.target_date != target_date
            or bundle.expected_segments != (market,)
            or tuple(doc.segment for doc in bundle.documents) != (market,)
        ):
            raise ValueError("one complete matching edition is required for each market")
    return _bundle_from_documents(
        target_date=target_date,
        expected=expected,
        input_absences={},
        staged_artifacts={s: b.promotion_manifest for s, b in zip(expected, bundles, strict=True)},
        documents=tuple(d for b in bundles for d in b.documents),
        segment_outcomes=tuple(o for b in bundles for o in b.segment_outcomes),
    )


def _bundle_from_documents(
    *,
    target_date: date,
    expected: tuple[MarketSegment, ...],
    input_absences: Mapping[MarketSegment, SegmentInputAbsence],
    staged_artifacts: Mapping[MarketSegment, tuple[StagedArtifact, ...]],
    documents: Sequence[FinalizedPublicDocument],
    segment_outcomes: Sequence[SegmentFinalizationOutcome],
) -> FinalizedPublicBundle:
    canonical_documents = tuple(documents)
    outcomes = tuple(segment_outcomes)
    if not canonical_documents:
        raise ValueError("finalized bundle must contain at least one document")
    if tuple(outcome.segment for outcome in outcomes) != expected:
        raise ValueError("segment_outcomes must cover expected_segments in order")
    for outcome in outcomes:
        known_absence = outcome.segment in input_absences
        if known_absence != (outcome.state == "generation_absent"):
            raise ValueError("generation_absent outcomes must exactly match E1 input_absences")
    finalized_segments = tuple(
        outcome.segment
        for outcome in outcomes
        if outcome.state in {"finalized", "finalized_degraded"}
    )
    if tuple(document.segment for document in canonical_documents) != finalized_segments:
        raise ValueError("documents must match finalized outcomes in expected order")
    if any(document.target_date != target_date for document in canonical_documents):
        raise ValueError("all finalized documents must share context target_date")
    document_outcomes = tuple(
        outcome for outcome in outcomes if outcome.state in {"finalized", "finalized_degraded"}
    )
    for document, outcome in zip(canonical_documents, document_outcomes, strict=True):
        if document.numeric_containment_outcomes != outcome.numeric_containment_outcomes:
            raise ValueError("document/outcome numeric containment witnesses must match")

    artifact_by_id = {
        artifact.artifact_id: artifact
        for segment in expected
        for artifact in staged_artifacts.get(segment, ())
    }
    manifest: list[StagedArtifact] = []
    for document in canonical_documents:
        for artifact_id in document.staged_artifact_ids:
            artifact = artifact_by_id.get(artifact_id)
            if artifact is None or artifact.segment != document.segment:
                raise ValueError("sealed document references an unknown E1 staged artifact")
            manifest.append(artifact)
    _require_unique(
        tuple(artifact.artifact_id for artifact in manifest),
        field_name="promotion_manifest artifact IDs",
    )

    bundle = object.__new__(FinalizedPublicBundle)
    object.__setattr__(bundle, "target_date", target_date)
    object.__setattr__(bundle, "documents", canonical_documents)
    object.__setattr__(bundle, "expected_segments", expected)
    object.__setattr__(bundle, "segment_outcomes", outcomes)
    object.__setattr__(bundle, "promotion_manifest", tuple(manifest))
    return bundle


_FINALIZATION_VALUE_ERROR_CAUSE_CODES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "watchpoint_synthesized must be a non-negative int": ("value_error.watchpoint_synthesized"),
        "watchpoint result markdown must not be empty": "value_error.watchpoint_markdown",
        "usable_card_count must be a non-negative int": "value_error.watchpoint_usable_count",
        "synthesized_card_count must be a non-negative int no greater than usable cards": (
            "value_error.watchpoint_synthesized_count"
        ),
        "rendered watchpoint result requires usable cards and no reason": (
            "value_error.watchpoint_rendered_state"
        ),
        "limited watchpoint result requires zero cards and watchpoint_unavailable": (
            "value_error.watchpoint_limited_state"
        ),
        "watchpoint result state must be rendered or limited": "value_error.watchpoint_state",
        "watchpoint input markdown must not be empty": "value_error.watchpoint_input",
        "watchpoint render segment is required with a value payload": (
            "value_error.watchpoint_segment_required"
        ),
        "watchpoint value payload segment must match render segment": (
            "value_error.watchpoint_segment_mismatch"
        ),
        "preserved watchpoint fragments must not be empty": (
            "value_error.watchpoint_fragment_empty"
        ),
        "preserved watchpoint fragments must be unique": (
            "value_error.watchpoint_fragment_duplicate"
        ),
        "preserved watchpoint fragment must occur at most once": (
            "value_error.watchpoint_fragment_occurrence"
        ),
        "watchpoint result can only be accumulated during assembly": (
            "value_error.watchpoint_phase"
        ),
        "reader assembly must produce exactly one matching watchpoint result": (
            "value_error.watchpoint_observer_cardinality"
        ),
        "reader assembly must produce exactly one segment result": (
            "value_error.reader_result_cardinality"
        ),
        "reader assembly requires an active segment context": ("value_error.reader_active_segment"),
    }
)


def _bounded_finalization_cause_code(cause: Exception | None) -> str | None:
    """Classify an internal cause without serializing its message or payload."""

    if cause is None:
        return None
    if isinstance(cause, ValueError):
        return _FINALIZATION_VALUE_ERROR_CAUSE_CODES.get(
            str(cause),
            "value_error.unclassified",
        )
    return "exception.unclassified"


class PublicDocumentFinalizationError(Exception):
    """Bounded, R13-safe error for finalization contract failures."""

    def __init__(
        self,
        *,
        target_date: date,
        segment: MarketSegment | None,
        phase: str,
        issue_codes: Sequence[str],
        cause: Exception | None = None,
        blocked_issue_codes_by_segment: Mapping[MarketSegment, Sequence[str]] | None = None,
    ) -> None:
        if not phase or len(phase) > 64 or re.fullmatch(r"[a-z0-9._-]+", phase) is None:
            raise ValueError("phase must be a bounded machine-readable value")
        self.target_date = target_date
        self.segment = segment
        self.phase = phase
        self.issue_codes = _canonical_issue_codes(issue_codes)
        self.blocked_issue_codes_by_segment = _freeze_mapping(
            {
                segment: _canonical_issue_codes(codes)
                for segment, codes in (blocked_issue_codes_by_segment or {}).items()
            }
        )
        self.cause = cause
        self.cause_code = _bounded_finalization_cause_code(cause)
        segment_label = segment if segment is not None else "bundle"
        codes = ",".join(self.issue_codes) if self.issue_codes else "unspecified"
        cause_suffix = f" cause_code={self.cause_code}" if self.cause_code is not None else ""
        super().__init__(
            f"public document finalization failed: date={target_date.isoformat()} "
            f"segment={segment_label} phase={phase} codes={codes}{cause_suffix}"
        )


__all__ = [
    "FinalizedPublicBundle",
    "FinalizedPublicDocument",
    "finalize_public_bundle",
]
