"""u69 — cross-surface canonical quality-snapshot consistency validator.

The public quality surfaces for one ``(date)`` are derived from several
artifacts that are produced by different stages:

* per-segment markdown status blocks in
  ``archive/{segment}/YYYY/MM/YYYY-MM-DD.md`` (``**데이터 상태**`` line),
* the append-only ``archive/_meta/quality_history.jsonl`` row,
* the rendered ``site_docs/quality.md`` dashboard,
* the latest / archive index status cards.

Before u69 these could silently disagree: a segment body could declare
``실패`` / ``제한`` / ``[데이터부족]`` while the public dashboard rendered
``0`` failed sources or ``n/a`` liveness, implying a healthier run than
the archive actually recorded. That is a reader-trust defect.

This module does **not** redefine severity tiers, KPI families, or
collection (u54 / u62 / u65 own those). It only validates that all
public surfaces agree on the *same* canonical snapshot for a date and
returns deterministic, stable error codes when they do not.

Canonical snapshot definition for a date:

* **worst status** — the worst (highest ranked) of the per-segment
  statuses parsed from segment markdown status blocks, reconciled with
  ``quality_history.jsonl.worst_severity`` when present. ``failed`` >
  ``limited`` > ``partial`` > ``normal``.
* **has failed evidence** — any segment markdown status block reports a
  non-zero ``실패`` source count, or the history row carries
  ``total_failed_sources > 0``.

Pure functions — callers (replay harness, publish boundary) supply the
artifact text / paths; nothing here mutates the archive or hits a
network / LLM.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING, Final

from investo._internal.data_limited_segment import edition_quality_counts, is_data_limited_markdown
from investo.models.event_quality import EventCoverage, parse_public_event_coverage
from investo.models.segments import (
    COVERAGE_STATUS_LABELS,
    CRYPTO,
    DOMESTIC_EQUITY,
    SEGMENT_LABELS,
    US_EQUITY,
    CoverageStatus,
    MarketSegment,
)
from investo.publisher.evidence_accounting import count_rendered_evidence

if TYPE_CHECKING:
    from investo.briefing.quality_eval import QualityKPIs

# Severity ranking — identical ordering to u54's ``_SEVERITY_RANK`` but
# kept local so this module does not depend on quality_history internals.
# A divergence between the two would be caught by the unit tests that
# pin both maps.
_SEVERITY_RANK: Final[dict[str, int]] = {
    "normal": 0,
    "partial": 1,
    "limited": 2,
    "failed": 3,
}

# Reverse-map the Korean status label rendered in the segment status
# block (``**데이터 상태**: 실패 — ...``) back to the canonical tier.
_LABEL_TO_STATUS: Final[dict[str, CoverageStatus]] = {
    label: status for status, label in COVERAGE_STATUS_LABELS.items()
}

_STATUS_BLOCK_RE: Final[re.Pattern[str]] = re.compile(r"\*\*데이터 상태\*\*\s*:\s*([^\s—·\n]+)")
# ``> **소스 카운트**: 수집 대상 5 / 성공 1 / 0건 0 / 실패 3 / 본문 사용 2``
_FAILED_COUNT_RE: Final[re.Pattern[str]] = re.compile(r"실패\s+(\d+)")
_SEGMENTS: Final[tuple[MarketSegment, ...]] = (DOMESTIC_EQUITY, US_EQUITY, CRYPTO)

# Error codes — stable, machine-greppable.
CODE_STATUS_MISMATCH: Final[str] = "quality.status_mismatch"
CODE_HOME_MISMATCH: Final[str] = "quality.home_mismatch"
CODE_FAILED_COUNT_MISMATCH: Final[str] = "quality.failed_count_mismatch"
CODE_DENOMINATOR_UNKNOWN_BUT_EVIDENCE: Final[str] = (
    "quality.denominator_unknown_but_evidence_present"
)
CODE_QUALITY_PAGE_MISSING: Final[str] = "quality.quality_page_missing"
CODE_CURRENT_RUN_UNDERSTATED: Final[str] = "quality.current_run_understated"
CODE_BODY_EVIDENCE_UNTRACKED: Final[str] = "quality.body_evidence_untracked"
CODE_EVENT_COVERAGE_MISMATCH: Final[str] = "quality.event_coverage_mismatch"


@dataclass(frozen=True, slots=True)
class ConsistencyFinding:
    """One canonical-consistency violation for a ``(date)``.

    ``skipped=True`` marks a surface that could not be compared because
    its artifact was not generated in this run (e.g. ``site_docs/quality.md``
    is absent). A skipped finding is *not* a pass and *not* a failure —
    callers record it but it never causes the gate to fail.
    """

    code: str
    segment: MarketSegment | None
    message: str
    skipped: bool = False

    @property
    def is_failure(self) -> bool:
        return not self.skipped


@dataclass(frozen=True, slots=True)
class SegmentStatusBlock:
    """Parsed view of one segment markdown status block."""

    segment: MarketSegment
    status: CoverageStatus | None
    failed_count: int
    body_used_count: int | None
    body_used_observed: bool
    known_body_evidence_count: int
    data_limited: bool


@dataclass(frozen=True, slots=True)
class CanonicalQualitySnapshot:
    """The one snapshot every public surface for a date must agree with.

    Built from segment markdown status blocks reconciled with the
    quality-history row. ``worst_status`` is ``None`` only when no
    segment artifact and no history row exist for the date (genuinely
    unknown).
    """

    target_date: date
    worst_status: CoverageStatus | None
    has_failed_evidence: bool
    history_worst_severity: str | None
    history_total_failed_sources: int | None
    segment_blocks: tuple[SegmentStatusBlock, ...]
    current_run_zero_item_sources: int
    current_run_core_missing_segments: int
    current_run_segments_limited_or_worse: int
    current_run_data_limited_briefings: int
    current_run_briefings_observed: int
    event_coverage: dict[MarketSegment, EventCoverage] | None = None
    event_coverage_invalid: bool = False
    event_coverage_seal_mismatch: bool = False


def parse_segment_status_block(text: str, segment: MarketSegment) -> SegmentStatusBlock:
    """Extract the canonical status + failed-source count from one segment body."""
    edition = edition_quality_counts(text)
    if edition is not None:
        source_limited, count = edition
        return SegmentStatusBlock(
            segment,
            "limited" if source_limited else "normal",
            0,
            count,
            True,
            count,
            data_limited=source_limited and count == 0,
        )
    status: CoverageStatus | None = None
    match = _STATUS_BLOCK_RE.search(text)
    if match is not None:
        status = _LABEL_TO_STATUS.get(match.group(1).strip())
    failed_match = _FAILED_COUNT_RE.search(text)
    failed_count = int(failed_match.group(1)) if failed_match is not None else 0
    body_used_count, body_used_observed = _parse_body_used_count(text)
    known_body_evidence_count = count_rendered_evidence(text, segment=segment).body_used_count
    return SegmentStatusBlock(
        segment=segment,
        status=status,
        failed_count=failed_count,
        body_used_count=body_used_count,
        body_used_observed=body_used_observed,
        known_body_evidence_count=known_body_evidence_count,
        data_limited=is_data_limited_markdown(text),
    )


def load_quality_history_row(target_date: date, history_path: Path) -> dict[str, object] | None:
    """Return the JSONL row for ``target_date`` (or ``None``)."""
    if not history_path.exists():
        return None
    wanted = target_date.isoformat()
    with history_path.open("r", encoding="utf-8") as fp:
        for raw in fp:
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and parsed.get("date") == wanted:
                return parsed
    return None


def build_canonical_snapshot(
    target_date: date,
    *,
    segment_texts: dict[MarketSegment, str],
    history_row: dict[str, object] | None,
    expected_event_coverage: Mapping[MarketSegment, EventCoverage] | None = None,
) -> CanonicalQualitySnapshot:
    """Derive the canonical snapshot from segment bodies + history row."""
    blocks: list[SegmentStatusBlock] = []
    for segment in _SEGMENTS:
        text = segment_texts.get(segment)
        if text is None:
            continue
        blocks.append(parse_segment_status_block(text, segment))

    worst_rank = -1
    worst_status: CoverageStatus | None = None
    for block in blocks:
        if block.status is None:
            continue
        rank = _SEVERITY_RANK.get(block.status, -1)
        if rank > worst_rank:
            worst_rank = rank
            worst_status = block.status

    history_worst: str | None = None
    history_failed: int | None = None
    current_run_zero_item_sources = 0
    current_run_core_missing_segments = 0
    current_run_segments_limited_or_worse = 0
    current_run_data_limited_briefings = sum(1 for block in blocks if block.data_limited)
    current_run_briefings_observed = len(blocks)
    if history_row is not None:
        raw_worst = history_row.get("worst_severity")
        if isinstance(raw_worst, str):
            history_worst = raw_worst
        raw_failed = history_row.get("total_failed_sources")
        if isinstance(raw_failed, int) and not isinstance(raw_failed, bool):
            history_failed = raw_failed
        current_run_zero_item_sources = _non_negative_int(
            history_row.get("current_run_zero_item_sources")
        )
        current_run_core_missing_segments = _non_negative_int(
            history_row.get("current_run_core_missing_segments")
        )
        current_run_segments_limited_or_worse = _non_negative_int(
            history_row.get("current_run_segments_limited_or_worse")
        )
        current_run_data_limited_briefings = max(
            current_run_data_limited_briefings,
            _non_negative_int(history_row.get("current_run_data_limited_briefings")),
        )
        current_run_briefings_observed = max(
            current_run_briefings_observed,
            _non_negative_int(history_row.get("current_run_briefings_observed")),
        )

    current_run_segments_limited_or_worse = max(
        current_run_segments_limited_or_worse,
        sum(1 for block in blocks if block.status in ("limited", "failed")),
    )

    # Reconcile worst status with the history severity (worst-wins, u54).
    if history_worst is not None:
        history_rank = _SEVERITY_RANK.get(history_worst, -1)
        if history_rank > worst_rank:
            worst_rank = history_rank
            # history_worst is one of the known severities by construction.
            worst_status = history_worst  # type: ignore[assignment]

    has_failed_evidence = any(block.failed_count > 0 for block in blocks) or (
        history_failed is not None and history_failed > 0
    )

    event_coverage = (
        parse_public_event_coverage(history_row.get("event_coverage"))
        if history_row and history_row.get("event_coverage_basis") == "terminal"
        else None
    )
    event_coverage_seal_mismatch = expected_event_coverage is not None and (
        event_coverage is None
        or {segment: value.model_dump(mode="json") for segment, value in event_coverage.items()}
        != {
            segment: value.model_dump(mode="json")
            for segment, value in expected_event_coverage.items()
        }
    )

    return CanonicalQualitySnapshot(
        target_date=target_date,
        worst_status=worst_status,
        has_failed_evidence=has_failed_evidence,
        history_worst_severity=history_worst,
        history_total_failed_sources=history_failed,
        segment_blocks=tuple(blocks),
        current_run_zero_item_sources=current_run_zero_item_sources,
        current_run_core_missing_segments=current_run_core_missing_segments,
        current_run_segments_limited_or_worse=current_run_segments_limited_or_worse,
        current_run_data_limited_briefings=current_run_data_limited_briefings,
        current_run_briefings_observed=current_run_briefings_observed,
        event_coverage=event_coverage,
        event_coverage_invalid=bool(
            history_row
            and history_row.get("event_coverage") is not None
            and (
                history_row.get("event_coverage_basis") != "terminal"
                or parse_public_event_coverage(history_row["event_coverage"]) is None
            )
        ),
        event_coverage_seal_mismatch=event_coverage_seal_mismatch,
    )


def check_quality_consistency(
    snapshot: CanonicalQualitySnapshot,
    *,
    quality_page_text: str | None,
    home_page_text: str | None = None,
) -> tuple[ConsistencyFinding, ...]:
    """Compare every public surface against the canonical snapshot.

    Returns deterministic findings. An empty tuple means all compared
    surfaces agree. ``quality_page_text=None`` records a skipped finding
    for the dashboard surface rather than failing.
    """
    findings: list[ConsistencyFinding] = []
    if home_page_text is not None:
        findings.extend(_check_home_cards(snapshot, home_page_text))

    if snapshot.event_coverage_invalid:
        findings.append(
            ConsistencyFinding(
                CODE_EVENT_COVERAGE_MISMATCH, None, "event coverage metadata is invalid"
            )
        )
    if snapshot.event_coverage_seal_mismatch:
        findings.append(
            ConsistencyFinding(
                CODE_EVENT_COVERAGE_MISMATCH,
                None,
                "event coverage history does not match sealed terminal measurements",
            )
        )
    if snapshot.event_coverage is not None and quality_page_text is not None:
        expected = render_event_coverage_section(snapshot.event_coverage)
        if _visible_event_coverage_sections(quality_page_text) != (expected.strip(),):
            findings.append(
                ConsistencyFinding(
                    CODE_EVENT_COVERAGE_MISMATCH,
                    None,
                    "event coverage page does not match terminal history counts and basis",
                )
            )

    # 1. Per-segment status block vs quality-history worst severity.
    #    History must not present a *better* worst severity than any
    #    segment body declares.
    if snapshot.worst_status is not None and snapshot.history_worst_severity is not None:
        canonical_rank = _SEVERITY_RANK.get(snapshot.worst_status, -1)
        history_rank = _SEVERITY_RANK.get(snapshot.history_worst_severity, -1)
        if history_rank < canonical_rank:
            findings.append(
                ConsistencyFinding(
                    CODE_STATUS_MISMATCH,
                    None,
                    f"{snapshot.target_date.isoformat()}: quality_history worst_severity="
                    f"{snapshot.history_worst_severity!r} is better than worst segment status="
                    f"{snapshot.worst_status!r}",
                )
            )

    # 2. failed-source count: any segment body declares failed sources but
    #    the history row records zero / omits the field.
    if snapshot.has_failed_evidence and (
        snapshot.history_total_failed_sources is not None
        and snapshot.history_total_failed_sources == 0
    ):
        findings.append(
            ConsistencyFinding(
                CODE_FAILED_COUNT_MISMATCH,
                None,
                f"{snapshot.target_date.isoformat()}: segment bodies report failed sources but "
                "quality_history total_failed_sources=0",
            )
        )

    # 3. quality.md dashboard surface.
    for block in snapshot.segment_blocks:
        if (
            block.known_body_evidence_count > 0
            and block.body_used_observed
            and (block.body_used_count or 0) == 0
        ):
            findings.append(
                ConsistencyFinding(
                    CODE_BODY_EVIDENCE_UNTRACKED,
                    block.segment,
                    f"{snapshot.target_date.isoformat()} {block.segment}: rendered body has "
                    f"{block.known_body_evidence_count} known evidence links/figures but "
                    "source-count body_used is zero or untracked",
                )
            )

    # 4. quality.md dashboard surface.
    if quality_page_text is None:
        findings.append(
            ConsistencyFinding(
                CODE_QUALITY_PAGE_MISSING,
                None,
                f"{snapshot.target_date.isoformat()}: site_docs/quality.md not generated this run",
                skipped=True,
            )
        )
    else:
        findings.extend(_check_quality_page(snapshot, quality_page_text))

    return tuple(findings)


def _visible_event_coverage_sections(markdown: str) -> tuple[str, ...]:
    """Compare the single visible section, ignoring hidden comments/code fences."""
    without_comments = re.sub(r"<!--.*?(?:-->|\Z)", "", markdown, flags=re.DOTALL)
    visible: list[str] = []
    fence_character: str | None = None
    fence_length = 0
    for line in without_comments.splitlines():
        match = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if match:
            marker = match.group(1)
            if fence_character is None:
                fence_character, fence_length = marker[0], len(marker)
            elif (
                marker[0] == fence_character
                and len(marker) >= fence_length
                and not line[match.end() :].strip()
            ):
                fence_character = None
            continue
        if fence_character is None:
            visible.append(line)
    return tuple(
        match.group(0).strip()
        for match in re.finditer(
            r"(?m)^ {0,3}##[ \t]+중요 사건 반영(?:[ \t]+#+)?[ \t]*\n"
            r".*?(?=^ {0,3}#{1,2}[ \t]+|\Z)",
            "\n".join(visible),
            flags=re.DOTALL,
        )
    )


def render_event_coverage_section(coverages: dict[MarketSegment, EventCoverage]) -> str:
    """Small current-run projection; never infer missing history or worldwide recall."""
    states = {
        None: "미집계",
        "hard_trust_blocked": "신뢰 검증 차단",
        "classification_unavailable": "분류 미완료",
        "finalization_unavailable": "본문 검증 미완료",
        "source_limited": "수집 제한",
        "detail_limited": "세부 근거 제한",
        "no_qualifying_event": "설명 충족 사건 없음",
        "qualified": "검증 충족",
    }
    lines = [
        "## 중요 사건 반영",
        "",
        "최종 본문 검증 기준이며 원격 게시 확정 집계가 아닙니다. "
        "수집 후보 안의 반영률로, 전체 뉴스 포착률을 뜻하지 않습니다. 미집계는 0건과 다릅니다.",
        "",
        "| 구분 | 후보/선정/입력 | 본문/충족/제한 | 요약/누락/근거 위반 | 반영률 | 충족률 | 상태 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for segment, coverage in sorted(coverages.items()):
        counts = [
            "/".join("미집계" if value is None else str(value) for value in group)
            for group in (
                (
                    coverage.collected_candidate_count,
                    coverage.selected_count,
                    coverage.prompted_count,
                ),
                (
                    coverage.terminal_event_count,
                    coverage.qualified_event_count,
                    coverage.details_limited_count,
                ),
                (coverage.summary_event_count, coverage.omitted_count, coverage.unsupported_count),
            )
        ]
        rates = [
            "미집계" if rate is None else f"{rate:.1%}"
            for rate in (coverage.selection_coverage, coverage.qualified_coverage)
        ]
        lines.append(
            "| "
            + " | ".join(
                [
                    SEGMENT_LABELS[segment],
                    *counts,
                    *rates,
                    states[coverage.state],
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def _check_quality_page(
    snapshot: CanonicalQualitySnapshot,
    quality_page_text: str,
) -> tuple[ConsistencyFinding, ...]:
    """Dashboard must not render n/a / 0 where the snapshot carries evidence."""
    findings: list[ConsistencyFinding] = []
    failed_line = _dashboard_metric_value(quality_page_text, "실패한 소스 누적")
    if snapshot.has_failed_evidence and failed_line is not None and _is_zero_or_na(failed_line):
        findings.append(
            ConsistencyFinding(
                CODE_DENOMINATOR_UNKNOWN_BUT_EVIDENCE,
                None,
                f"{snapshot.target_date.isoformat()}: quality.md renders 실패한 소스 누적="
                f"{failed_line!r} but segment/history evidence shows failed sources",
            )
        )
    metric_floors = (
        ("0건 반환 소스 누적", snapshot.current_run_zero_item_sources),
        ("핵심 소스 결손 세그먼트", snapshot.current_run_core_missing_segments),
        ("제한/실패 세그먼트", snapshot.current_run_segments_limited_or_worse),
    )
    for label, floor in metric_floors:
        rendered = _dashboard_metric_value(quality_page_text, label)
        if floor > 0 and rendered is not None and _metric_int(rendered) < floor:
            findings.append(
                ConsistencyFinding(
                    CODE_CURRENT_RUN_UNDERSTATED,
                    None,
                    f"{snapshot.target_date.isoformat()}: quality.md renders {label}="
                    f"{rendered!r} below current-run evidence {floor}",
                )
            )
    fallback_line = _dashboard_metric_value(quality_page_text, "데이터 부족 폴백")
    fallback_denominator = _dashboard_metric_denominator(quality_page_text, "데이터 부족 폴백")
    # The page covers a trailing window. Today's known limited documents are
    # a floor on its numerator, compared using the page's own denominator.
    window_size = _metric_int(fallback_denominator) if fallback_denominator is not None else 0
    expected_fallback_pct = (
        snapshot.current_run_data_limited_briefings / window_size * 100 if window_size else 0.0
    )
    if (
        snapshot.current_run_data_limited_briefings > 0
        and fallback_line is not None
        and _metric_pct(fallback_line) + 0.05 < expected_fallback_pct
    ):
        findings.append(
            ConsistencyFinding(
                CODE_CURRENT_RUN_UNDERSTATED,
                None,
                f"{snapshot.target_date.isoformat()}: quality.md renders 데이터 부족 폴백="
                f"{fallback_line!r} below current-run evidence "
                f"{snapshot.current_run_data_limited_briefings}",
            )
        )
    if (
        snapshot.current_run_briefings_observed > 0
        and fallback_line is not None
        and window_size < snapshot.current_run_briefings_observed
    ):
        findings.append(
            ConsistencyFinding(
                CODE_CURRENT_RUN_UNDERSTATED,
                None,
                f"{snapshot.target_date.isoformat()}: quality.md renders 데이터 부족 폴백 "
                f"denominator={fallback_denominator!r} below current-run observed "
                f"{snapshot.current_run_briefings_observed}",
            )
        )
    return tuple(findings)


def _dashboard_metric_value(text: str, label: str) -> str | None:
    """Return the value cell of a ``| label | value | denom |`` table row."""
    pattern = re.compile(
        rf"\|\s*{re.escape(label)}\s*\|\s*([^|]+?)\s*\|",
    )
    match = pattern.search(text)
    if match is None:
        return None
    return match.group(1).strip()


def _dashboard_metric_denominator(text: str, label: str) -> str | None:
    pattern = re.compile(
        rf"\|\s*{re.escape(label)}\s*\|\s*[^|]+?\s*\|\s*([^|]+?)\s*\|",
    )
    match = pattern.search(text)
    if match is None:
        return None
    return match.group(1).strip()


def _metric_int(value: str) -> int:
    match = re.search(r"\d+", value)
    if match is None:
        return 0
    return int(match.group(0))


def _metric_pct(value: str) -> float:
    match = re.search(r"\d+(?:\.\d+)?", value)
    if match is None:
        return 0.0
    return float(match.group(0))


def _non_negative_int(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return 0
    return value


def _parse_body_used_count(text: str) -> tuple[int | None, bool]:
    match = re.search(
        r"(?m)^>\s*\*\*소스 카운트\*\*:\s*.*?\b본문 사용\s+(미집계|\d+)",
        text,
    )
    if match is None:
        return None, False
    raw = match.group(1)
    if raw == "미집계":
        return None, True
    return int(raw), True


def _is_zero_or_na(value: str) -> bool:
    cleaned = value.strip().rstrip("회건%").strip()
    if cleaned in ("n/a", "0", "0.0", "0.0%"):
        return True
    return cleaned in ("0회", "0건")


def reconcile_kpis_with_history(
    kpis: QualityKPIs,
    *,
    target_date: date,
    history_path: Path,
) -> QualityKPIs:
    """u69 — raise the dashboard failed-source floor to canonical evidence.

    The trailing-window KPIs are computed from ``coverage.jsonl``, which
    can be empty / lagging while the canonical ``quality_history.jsonl``
    row for ``target_date`` already records ``total_failed_sources > 0``.
    Rendering ``실패한 소스 누적 = 0`` in that case is the contradiction
    u69 closes: the public dashboard would look healthier than the
    archive. When the history evidence exceeds the coverage-derived
    count we bump ``failed_sources`` (and, when zero, ``runs_observed``
    + ``runs_with_failed_source`` so the liveness rate also reflects the
    failure) so the rendered dashboard agrees with the same canonical
    snapshot the publish-boundary gate validates against.

    Returns the KPIs unchanged when no reconciliation is needed (pure,
    idempotent).
    """
    row = load_quality_history_row(target_date, history_path)
    if row is None:
        return kpis
    raw_failed = _non_negative_int(row.get("total_failed_sources"))
    current_configured = _non_negative_int(row.get("current_run_configured_sources"))
    current_attempted = _non_negative_int(row.get("current_run_attempted_sources"))
    current_skipped = _non_negative_int(row.get("current_run_skipped_sources"))
    if current_configured > 0:
        if kpis.source_counts_by_date:
            # Replace this day's stale coverage measurement instead of double-counting a rerun.
            counts = {
                day: (configured, skipped, failed, zero)
                for day, configured, skipped, failed, zero in kpis.source_counts_by_date
            }
            counts[target_date.isoformat()] = (
                current_configured,
                current_skipped,
                raw_failed,
                _non_negative_int(row.get("current_run_zero_item_sources")),
            )
            kpis = dataclasses.replace(
                kpis,
                configured_sources=sum(configured for configured, _, _, _ in counts.values()),
                skipped_sources=sum(skipped for _, skipped, _, _ in counts.values()),
                failed_sources=sum(failed for _, _, failed, _ in counts.values()),
                zero_item_sources=sum(zero for _, _, _, zero in counts.values()),
                runs_attempted=sum(
                    configured > skipped for configured, skipped, _, _ in counts.values()
                ),
                runs_with_failed_source=sum(failed > 0 for _, _, failed, _ in counts.values()),
                runs_observed=max(kpis.runs_observed, len(counts)),
                source_counts_by_date=tuple(
                    (day, *values) for day, values in sorted(counts.items())
                ),
            )
        else:
            # Legacy/manual KPI inputs have no per-day attribution; retain conservative floors.
            skipped_floor = max(kpis.skipped_sources, current_skipped)
            kpis = dataclasses.replace(
                kpis,
                skipped_sources=skipped_floor,
                configured_sources=max(
                    kpis.configured_sources, current_configured, skipped_floor + current_attempted
                ),
            )
    current_run_zero_item_sources = _non_negative_int(row.get("current_run_zero_item_sources"))
    current_run_core_missing_segments = _non_negative_int(
        row.get("current_run_core_missing_segments")
    )
    current_run_segments_limited_or_worse = _non_negative_int(
        row.get("current_run_segments_limited_or_worse")
    )
    current_run_data_limited_briefings = _non_negative_int(
        row.get("current_run_data_limited_briefings")
    )
    current_run_briefings_observed = _non_negative_int(row.get("current_run_briefings_observed"))
    if (
        raw_failed <= 0
        and current_configured <= 0
        and current_run_zero_item_sources <= 0
        and current_run_core_missing_segments <= 0
        and current_run_segments_limited_or_worse <= 0
        and current_run_data_limited_briefings <= 0
        and current_run_briefings_observed <= 0
    ):
        return kpis
    if (
        kpis.failed_sources >= raw_failed
        and kpis.skipped_sources >= current_skipped
        and kpis.configured_sources >= current_configured
        and (current_attempted == 0 or kpis.liveness_denominator > 0)
        and kpis.zero_item_sources >= current_run_zero_item_sources
        and kpis.core_missing_segments >= current_run_core_missing_segments
        and kpis.segments_limited_or_worse >= current_run_segments_limited_or_worse
        and kpis.briefings_data_limited >= current_run_data_limited_briefings
        and kpis.briefings_observed >= current_run_briefings_observed
    ):
        return kpis
    runs_observed = max(kpis.runs_observed, 1)
    runs_with_failed = max(kpis.runs_with_failed_source, 1 if raw_failed > 0 else 0)
    return dataclasses.replace(
        kpis,
        failed_sources=max(kpis.failed_sources, raw_failed),
        configured_sources=max(kpis.configured_sources, current_configured),
        skipped_sources=max(kpis.skipped_sources, current_skipped),
        zero_item_sources=max(kpis.zero_item_sources, current_run_zero_item_sources),
        core_missing_segments=max(kpis.core_missing_segments, current_run_core_missing_segments),
        segments_limited_or_worse=max(
            kpis.segments_limited_or_worse,
            current_run_segments_limited_or_worse,
        ),
        briefings_data_limited=max(
            kpis.briefings_data_limited,
            current_run_data_limited_briefings,
        ),
        briefings_observed=max(kpis.briefings_observed, current_run_briefings_observed),
        runs_observed=runs_observed,
        runs_with_failed_source=runs_with_failed,
        runs_attempted=(
            max(kpis.runs_attempted, 1 if raw_failed > 0 or current_attempted > 0 else 0)
            if kpis.runs_attempted is not None
            else (1 if current_attempted > 0 else 0)
            if current_skipped > 0 and kpis.runs_observed == 0
            else None
        ),
    )


def validate_date_quality_consistency(
    target_date: date,
    *,
    segment_texts: dict[MarketSegment, str],
    history_path: Path,
    quality_page_text: str | None,
    expected_event_coverage: Mapping[MarketSegment, EventCoverage] | None = None,
    home_page_text: str | None = None,
) -> tuple[ConsistencyFinding, ...]:
    """End-to-end convenience: load history row, build snapshot, validate."""
    history_row = load_quality_history_row(target_date, history_path)
    snapshot = build_canonical_snapshot(
        target_date,
        segment_texts=segment_texts,
        history_row=history_row,
        expected_event_coverage=expected_event_coverage,
    )
    return check_quality_consistency(
        snapshot,
        quality_page_text=quality_page_text,
        home_page_text=home_page_text,
    )


class _HomeCardParser(HTMLParser):
    """Read explicit public card fields; summaries cannot impersonate a badge."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[tuple[dict[str, str | None], dict[str, list[str]]]] = []
        self.stack: list[tuple[str, str | None]] = []
        self.current: tuple[dict[str, str | None], dict[str, list[str]]] | None = None
        self.card_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "article" and "investo-market-card" in (values.get("class") or "").split():
            self.current = (values, {})
            self.cards.append(self.current)
            self.card_depth = len(self.stack)
        field = values.get("data-investo-field")
        if self.current is not None and field is not None:
            self.current[1].setdefault(field, []).append("")
        if tag not in {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }:
            self.stack.append((tag, field))

    def handle_data(self, data: str) -> None:
        if self.current is not None:
            for _, field in reversed(self.stack):
                if field is not None:
                    self.current[1][field][-1] += data
                    break

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                self.stack = self.stack[:index]
                if self.current is not None and index <= self.card_depth:
                    self.current = None
                break


def _check_home_cards(
    snapshot: CanonicalQualitySnapshot,
    home_page_text: str,
) -> tuple[ConsistencyFinding, ...]:
    parser = _HomeCardParser()
    parser.feed(home_page_text)
    parser.close()
    blocks = {block.segment: block for block in snapshot.segment_blocks}
    failures: list[ConsistencyFinding] = []
    if len(parser.cards) != len(_SEGMENTS):
        failures.append(
            ConsistencyFinding(CODE_HOME_MISMATCH, None, "home must contain three cards")
        )
    for segment in _SEGMENTS:
        matches = [card for card in parser.cards if card[0].get("data-segment") == segment]
        block = blocks.get(segment)
        generated = block is not None
        status = block.status if block else None
        iso = snapshot.target_date.isoformat()
        expected = {
            "market": SEGMENT_LABELS[segment],
            "date": f"발행 {iso}" if generated else f"{iso} 미발행",
            "quality": (
                f"근거 상태: {COVERAGE_STATUS_LABELS[status]}" if status else "근거 상태 미확인"
            )
            if generated
            else "근거 상태 해당 없음",
        }
        valid = len(matches) == 1
        if valid:
            attrs, fields = matches[0]
            valid = (
                attrs.get("data-target-date") == iso
                and attrs.get("data-generated") == str(generated).lower()
                and attrs.get("data-quality") == ((status or "unknown") if generated else "absent")
                and all(fields.get(key) == [value] for key, value in expected.items())
            )
        if not valid:
            failures.append(
                ConsistencyFinding(
                    CODE_HOME_MISMATCH,
                    segment,
                    f"{iso} {segment}: home date/status/availability mismatch",
                )
            )
    return tuple(failures)


__all__ = [
    "CODE_BODY_EVIDENCE_UNTRACKED",
    "CODE_CURRENT_RUN_UNDERSTATED",
    "CODE_DENOMINATOR_UNKNOWN_BUT_EVIDENCE",
    "CODE_EVENT_COVERAGE_MISMATCH",
    "CODE_FAILED_COUNT_MISMATCH",
    "CODE_HOME_MISMATCH",
    "CODE_QUALITY_PAGE_MISSING",
    "CODE_STATUS_MISMATCH",
    "CanonicalQualitySnapshot",
    "ConsistencyFinding",
    "SegmentStatusBlock",
    "build_canonical_snapshot",
    "check_quality_consistency",
    "load_quality_history_row",
    "parse_segment_status_block",
    "reconcile_kpis_with_history",
    "render_event_coverage_section",
    "validate_date_quality_consistency",
]
