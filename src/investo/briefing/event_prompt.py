"""One selection/accounting path for v2 evidence and later synthesis consumers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from investo.briefing._assembly.markdown_render import (
    _render_grouped_sections,
    _render_unassigned,
    _sort_for_story,
)
from investo.briefing._core.classification import EventClassificationResult
from investo.briefing._core.section_planning import SectionPlan
from investo.briefing.event_evidence import build_event_candidates
from investo.briefing.event_input import item_evidence_key
from investo.briefing.event_selection import select_events
from investo.models import NormalizedItem
from investo.models.event_context import ContextClassificationResult
from investo.models.events import EventIdentityReceipt, EventSelectionPlan, EvidenceDocument
from investo.models.segments import MarketSegment


def render_context_classification_prompt(
    evidence_json: str,
    *,
    segment: MarketSegment,
    assertion_hints: bool = False,
    result_type: type[ContextClassificationResult] = ContextClassificationResult,
) -> str:
    """V3 Stage-one template; evidence is the exact 24KiB-accounted buffer."""
    import json

    schema = json.dumps(result_type.model_json_schema(), ensure_ascii=False)
    hints_instruction = (
        "For nonnumeric article facts select a complete supplied assertion_hints frame; "
        "do not count or trim its text offsets again. Map subject/action/value/assertion "
        "coordinates to subject_refs/predicate_refs/value_refs/status_refs in the same chunk. "
        "Preserve the hint's actual/forecast status. Explicit source rows declaring their "
        "status may still use their exact literal component spans under the existing rules. "
        "Korean assertions without an unambiguous hint retain the original exact-ref "
        "validation path: preserve the complete multiword source actor, never split a name "
        "at a particle-like syllable. "
        "A hint only proves that literal source assertion, never its importance or a causal "
        "interpretation. Without a suitable frame or explicit status declaration, omit the fact; "
        "do not force a proposal, financial amount or unsupported grammar into an actual frame. "
        "Numeric required actuals continue to use their typed metadata_spans.\n"
        if assertion_hints
        else ""
    )
    return hints_instruction + (
        "Classify source-backed market events. Return only schema_version=3 JSON. "
        "Use transmitted item IDs and exact document/revision/chunk offsets. "
        "Offsets are zero-based Unicode codepoint indices with an exclusive end; "
        "each reference spans one to 240 codepoints. "
        "For numeric facts, every value_refs span contains the numeric token alone, "
        "without a metric, unit, JSON key, quotes or surrounding sentence. "
        "In source_metadata cite the JSON value of the matching component field; "
        "copy its exact [start,end] coordinates from that document's metadata_spans "
        "and the matching chunk_id and field; do not count JSON character positions again. "
        "Combine those coordinates with that context's document_id and revision_id "
        "to form the full ContextRef. These spans locate existing values only. "
        "Keep actual, forecast and consensus values and their status fields separate. "
        "Separate identity, fact, background, comparison, meaning, reaction and follow-up refs. "
        "Meaning/reaction refs may be independent of actor/fact refs, but must belong to "
        "the same event documents. Never invent URLs, times, units, periods, metrics or status. "
        "Bind subject, metric, value, unit and period separately. Preserve source status. "
        "Every fact needs nonempty status_refs proving its declared status. "
        "For nonnumeric news facts, cite the exact performed/announced verb in predicate_refs "
        "and use status_refs covering the complete source assertion (at most 240 codepoints), "
        "with the same subject, action and object/value. A word such as reported elsewhere "
        "does not prove a launch, signing or approval. Preserve future, negation and attribution; "
        "never turn an announcement of a plan into a completed action. "
        "Supported nonnumeric frames use a literal named subject, performed verb and "
        "the complete complement as value_refs "
        "(e.g. Acme today announced Widget\u2019s 2026 agenda). "
        "An event-name year may stay in that text phrase; amounts need numeric facts. "
        "If that status is unsupported, omit the fact rather than infer it. "
        "Preserve required release actuals; do not turn forecasts, calendars or repeated "
        "background into new results. No quotas or filler; a valid event array may be empty.\n"
        "Every required actual item ID must belong to an event with an actual fact from "
        "that item's document and nonempty metric_refs, unit_refs, period_refs and status_refs. "
        "For typed macro evidence use macro_actual, its macro_actual_status, unit or macro_unit, "
        "macro_release_period and macro_label (or the matching metric/series field). "
        "Use series_id or macro_label for metric_refs, never subject_refs; "
        "a subject reference can instead come from the source title or summary. "
        "Do not repair a failed reference by dropping a required item or its actual fact.\n"
        f"Recipient market: {segment}\nJSON schema:\n{schema}\n"
        f"Transmitted context:\n{evidence_json}"
    )


@dataclass(frozen=True, slots=True)
class EventPromptEvidence:
    event_plan: EventSelectionPlan
    grouped_sections: str
    unassigned: str
    row_count: int
    section_two_row_count: int
    prompted_items: tuple[NormalizedItem, ...]


def prepare_event_selection(
    classification: EventClassificationResult,
    items: Sequence[NormalizedItem],
    documents: Sequence[EvidenceDocument],
    *,
    observed_at: datetime,
    window_start: datetime,
    window_end: datetime,
    segment: MarketSegment,
    baseline: Sequence[EventIdentityReceipt] = (),
    baseline_available: bool = True,
) -> EventSelectionPlan:
    candidates = build_event_candidates(
        classification.events,
        items,
        documents,
        observed_at=observed_at,
        baseline=baseline,
        baseline_available=baseline_available,
    )
    return select_events(
        candidates,
        documents,
        segment=segment,
        window_start=window_start,
        window_end=window_end,
    )


def render_event_prompt_evidence(
    plan: SectionPlan,
    events: EventSelectionPlan,
    items: Sequence[NormalizedItem],
    documents: Sequence[EvidenceDocument],
    *,
    segment: MarketSegment | None,
) -> EventPromptEvidence:
    """Reserve real evidence rows, then fill grouped/unassigned without duplicates."""
    if len(items) != len(documents):
        raise ValueError("event evidence requires item-aligned document buffers")
    total_limit, section_limit = (32, 8) if segment == "crypto" else (48, 14)
    if events.evidence_row_count > min(total_limit, section_limit):
        raise ValueError("event plan exceeds synthesis evidence budget")
    document_keys = {
        item_evidence_key(item): (doc.document_id, doc.revision_id)
        for item, doc in zip(items, documents, strict=True)
    }
    used = {(d.document_id, d.revision_id) for d in events.evidence_documents}
    available = set(document_keys.values())
    if not used <= available:
        raise ValueError("event plan includes evidence outside the transmitted input")
    remaining = total_limit - events.evidence_row_count
    grouped: dict[int, tuple[NormalizedItem, ...]] = {}
    for section in (2, 3, 4, 5):
        limit = min(remaining, section_limit - (events.evidence_row_count if section == 2 else 0))
        rows: list[NormalizedItem] = []
        for item in _sort_for_story(
            plan.items_by_section.get(section, ()), story_metadata=plan.story_metadata
        ):
            if len(rows) >= limit:
                break
            key = document_keys[item_evidence_key(item)]
            if key not in used:
                used.add(key)
                rows.append(item)
        grouped[section] = tuple(rows)
        remaining -= len(rows)
    unassigned: list[NormalizedItem] = []
    for item in plan.unassigned:
        if len(unassigned) >= min(remaining, 4 if segment == "crypto" else 8):
            break
        key = document_keys[item_evidence_key(item)]
        if key not in used:
            used.add(key)
            unassigned.append(item)
    return EventPromptEvidence(
        event_plan=events,
        grouped_sections=_render_grouped_sections(
            grouped, story_metadata=plan.story_metadata, segment=segment
        ),
        unassigned=_render_unassigned(tuple(unassigned), segment=segment),
        row_count=len(used),
        section_two_row_count=events.evidence_row_count + len(grouped[2]),
        prompted_items=tuple(
            item for item in items if document_keys[item_evidence_key(item)] in used
        ),
    )
