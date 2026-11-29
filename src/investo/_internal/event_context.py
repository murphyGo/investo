"""Pure validation and exact-byte accounting for the v3 context boundary."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import ValidationError

from investo._internal.event_text_proof import (
    SOURCE_SENTENCE_BREAK,
    SOURCE_STATEMENT_BREAK,
    TextFactFrame,
    decision_outside_quotes,
    listing_decision_spans,
    prove_text_assertion,
)
from investo.models.event_context import (
    ContextClassificationResult,
    ContextEventDraft,
    ContextFactDraft,
    ContextReason,
    ContextRef,
    ContextRule,
    EventContextDocument,
    EventSupportVector,
)
from investo.models.event_evidence import event_digest

STAGE_ONE_CONTEXT_BYTES = 24 * 1024
STAGE_TWO_CONTEXT_BYTES = 16 * 1024
ContextLookup = Mapping[tuple[str, str], EventContextDocument]


class ContextEvidenceError(ValueError):
    """Only a closed token crosses the exception/log boundary."""

    def __init__(self, rule_code: ContextRule) -> None:
        super().__init__(rule_code)
        self.rule_code = rule_code


def context_lookup(
    documents: Sequence[EventContextDocument],
) -> dict[tuple[str, str], EventContextDocument]:
    result: dict[tuple[str, str], EventContextDocument] = {}
    for doc in documents:
        key = (doc.document_id, doc.revision_id)
        if key in result and result[key] != doc:
            raise ContextEvidenceError("context.buffer_conflict")
        result[key] = doc
    return result


def resolve_context_ref(
    ref: ContextRef, documents: Sequence[EventContextDocument] | ContextLookup
) -> str:
    lookup = documents if isinstance(documents, Mapping) else context_lookup(documents)
    doc = lookup.get((ref.document_id, ref.revision_id))
    if doc is None:
        raise ContextEvidenceError("context.unknown_document")
    if doc.source_status in {"failed", "unavailable"}:
        raise ContextEvidenceError("context.source_unavailable")
    chunk = next((chunk for chunk in doc.chunks if chunk.chunk_id == ref.chunk_id), None)
    if chunk is None:
        raise ContextEvidenceError("context.unknown_chunk")
    if ref.end > len(chunk.text):
        raise ContextEvidenceError("context.span_out_of_bounds")
    text = chunk.text[ref.start : ref.end]
    if not text.strip():
        raise ContextEvidenceError("context.blank_span")
    return text


def fact_context_refs(fact: ContextFactDraft) -> tuple[ContextRef, ...]:
    return tuple(
        dict.fromkeys(
            (
                *fact.subject_refs,
                *fact.predicate_refs,
                *fact.object_refs,
                *fact.metric_refs,
                *fact.value_refs,
                *fact.unit_refs,
                *fact.period_refs,
                *fact.status_refs,
            )
        )
    )


def event_context_refs(
    draft: ContextEventDraft, *, optional: bool = True
) -> tuple[ContextRef, ...]:
    refs = (
        *draft.actor_refs,
        *draft.action_refs,
        *draft.object_refs,
        *draft.relation_refs,
        *draft.impact_refs,
        *(ref for fact in draft.facts for ref in fact_context_refs(fact)),
    )
    if optional:
        refs += (
            *draft.meaning_refs,
            *draft.reaction_refs,
            *draft.background_refs,
            *draft.comparison_refs,
            *draft.follow_up_refs,
        )
    return tuple(dict.fromkeys(refs))


def validate_context_event(
    draft: ContextEventDraft, documents: Sequence[EventContextDocument], *, observed_at: datetime
) -> None:
    if observed_at.utcoffset() is None:
        raise ValueError("context observation must be timezone-aware")
    if not draft.item_ids or any(not 1 <= i <= len(documents) for i in draft.item_ids):
        raise ContextEvidenceError("context.item_mismatch")
    owners = _validate_owners(draft, documents)
    lookup = context_lookup(documents)
    for ref in event_context_refs(draft):
        if (ref.document_id, ref.revision_id) not in owners:
            raise ContextEvidenceError("context.item_mismatch")
        resolve_context_ref(ref, lookup)
    for fact in draft.facts:
        validate_context_fact(fact, lookup)
    _validate_literal_associations(draft, lookup)
    if draft.timing == "occurred":
        for item_id in draft.item_ids:
            for point in (
                documents[item_id - 1].time.occurred_at.value,
                documents[item_id - 1].time.announced_at.value,
            ):
                if point is not None and (
                    point > observed_at
                    if isinstance(point, datetime)
                    else point > observed_at.date()
                ):
                    raise ContextEvidenceError("context.future_occurred")


def _validate_owners(
    draft: ContextEventDraft, documents: Sequence[EventContextDocument]
) -> set[tuple[str, str]]:
    if max(draft.item_ids) > len(documents):
        raise ContextEvidenceError("context.item_mismatch")
    docs = tuple(documents[i - 1] for i in draft.item_ids)
    if any(doc.source_status in {"failed", "unavailable"} for doc in docs):
        raise ContextEvidenceError("context.source_unavailable")
    owners = {(doc.document_id, doc.revision_id) for doc in docs}
    if any((ref.document_id, ref.revision_id) not in owners for ref in event_context_refs(draft)):
        raise ContextEvidenceError("context.item_mismatch")
    return owners


_NUMERIC_TOKEN = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_STATUS_MARKERS = {
    "actual": {"actual", "reported", "실제", "실적", "발표치", "확정"},
    "forecast": {"forecast", "estimate", "estimated", "예상", "전망"},
    "scheduled": {"scheduled", "schedule", "예정"},
    "quoted_opinion": {"quoted_opinion", "opinion", "의견"},
}


def text_fact_frame(fact: ContextFactDraft, documents: ContextLookup) -> TextFactFrame | None:
    """Reconstruct a whole source assertion; generated labels are never proof."""
    if fact.value_kind != "text" or not fact.status_refs:
        return None
    if len(fact.value_refs) != 1:
        raise ContextEvidenceError("context.status_unbound")
    value_ref = fact.value_refs[0]
    owner = documents[(value_ref.document_id, value_ref.revision_id)]
    chunk = next(c for c in owner.chunks if c.chunk_id == value_ref.chunk_id)
    if chunk.source_locator == "source_metadata":
        raise ContextEvidenceError("context.status_unbound")
    separators = tuple(SOURCE_SENTENCE_BREAK.finditer(chunk.text))
    start = max((m.end() for m in separators if m.end() <= value_ref.start), default=0)
    end = min((m.end() for m in separators if m.start() >= value_ref.end), default=len(chunk.text))
    assertion = chunk.text[start:end].strip()
    for proof in fact.status_refs:
        if (proof.document_id, proof.revision_id, proof.chunk_id) != (
            value_ref.document_id,
            value_ref.revision_id,
            value_ref.chunk_id,
        ) or not start <= proof.start < proof.end <= end:
            raise ContextEvidenceError("context.status_unbound")

    def literal(refs: tuple[ContextRef, ...]) -> str:
        return " ".join(resolve_context_ref(ref, documents).strip() for ref in refs)

    frame = prove_text_assertion(
        predicate=fact.predicate,
        status=fact.status,
        subject=literal(fact.subject_refs),
        action=literal(fact.predicate_refs),
        object_label=literal(fact.object_refs),
        value=literal(fact.value_refs),
        assertion=assertion,
        status_proofs=tuple(
            resolve_context_ref(ref, documents).strip() for ref in fact.status_refs
        ),
    )
    if frame is None:
        raise ContextEvidenceError("context.status_unbound")
    spans = listing_decision_spans(assertion)
    if spans:
        # A repeated actor, action or rule in another chunk is not the
        # occurrence that proved this particular decision.
        offset = chunk.text.index(assertion, start, end)
        if not decision_outside_quotes(chunk.text, offset, offset + len(assertion)):
            raise ContextEvidenceError("context.status_unbound")
        components = [
            (fact.subject_refs, spans["subject"]),
            (fact.predicate_refs, spans["action"]),
            (fact.value_refs, spans["value"]),
        ]
        if fact.object_refs:
            components.append((fact.object_refs, spans["value"]))
        for refs, (begin, finish) in components:
            if len(refs) != 1 or refs[0] != value_ref.model_copy(
                update={"start": offset + begin, "end": offset + finish}
            ):
                raise ContextEvidenceError("context.status_unbound")
    return frame


def validate_context_fact(fact: ContextFactDraft, documents: ContextLookup) -> None:
    """Validate literal source components; absence never becomes semantic proof."""
    if len({(ref.document_id, ref.revision_id) for ref in fact_context_refs(fact)}) != 1:
        raise ContextEvidenceError("context.item_mismatch")
    for ref in fact_context_refs(fact):
        resolve_context_ref(ref, documents)
    if fact.predicate == "status_change" and fact.status == "actual":
        for ref in fact.value_refs:
            doc = documents[(ref.document_id, ref.revision_id)]
            chunk = next(c for c in doc.chunks if c.chunk_id == ref.chunk_id)
            context = chunk.text[max(0, ref.start - 100) : min(len(chunk.text), ref.end + 100)]
            if re.search(
                r"\b(?:not|never|no|without|cannot|can't|isn't|hasn't|didn't|won't)\b"
                r"|\b(?:if|may|might|could|would|will|unless|conditional|pending|expected)\b"
                r"|않|못했|못하|아니|미완료|미취소|취소하지|완료하지|예정|조건|경우|전망|예상",
                context,
                re.I,
            ):
                raise ContextEvidenceError("context.fact_invalid")
    component_fields = {
        "subject_refs": {"fact_subject", "issuer", "company_name"},
        "predicate_refs": {"fact_predicate", "fact_action"},
        "object_refs": {"fact_object", "product_name"},
        "metric_refs": {
            "fact_metric",
            "macro_event_metric",
            "macro_event_key",
            "macro_label",
            "series_id",
        },
        "unit_refs": {"unit", "fact_unit", "macro_event_unit", "macro_unit"},
        "period_refs": {
            "reference_period",
            "macro_release_period",
            "macro_event_period",
            "fact_period",
        },
    }
    for component, allowed in component_fields.items():
        for ref in getattr(fact, component):
            field = metadata_ref_field(ref, documents)
            if field is not None and field not in allowed:
                raise ContextEvidenceError("context.fact_invalid")
    if fact.value_kind == "numeric":
        for ref in fact.value_refs:
            value = unicodedata.normalize("NFKC", resolve_context_ref(ref, documents)).strip()
            if not _NUMERIC_TOKEN.fullmatch(value):
                raise ContextEvidenceError("context.fact_invalid")
    text_frame = text_fact_frame(fact, documents)
    if fact.status_refs:
        for ref in fact.status_refs:
            field = metadata_ref_field(ref, documents)
            if field is None and not any(
                (value.document_id, value.revision_id, value.chunk_id)
                == (ref.document_id, ref.revision_id, ref.chunk_id)
                and max(value.end, ref.end) - min(value.start, ref.start) <= 240
                for value in fact.value_refs
            ):
                raise ContextEvidenceError("context.status_unbound")
            if field is not None and field not in {
                "fact_status",
                "macro_status",
                "macro_event_status",
                "macro_actual_status",
                "macro_forecast_status",
                "macro_consensus_status",
            }:
                raise ContextEvidenceError("context.status_unbound")
        values = {
            resolve_context_ref(ref, documents).strip().casefold() for ref in fact.status_refs
        }
        if text_frame is None and not values <= _STATUS_MARKERS[fact.status]:
            raise ContextEvidenceError("context.status_unbound")
    status_fields = {"fact_status", "macro_status", "macro_event_status"}
    for owner_key in {(ref.document_id, ref.revision_id) for ref in fact.value_refs}:
        owner = documents[owner_key]
        fields: dict[str, object] = {}
        for chunk in owner.chunks:
            if chunk.source_locator == "source_metadata":
                fields.update(json.loads(chunk.text))
        values = {
            normalized_numeric_literal(resolve_context_ref(ref, documents))
            for ref in fact.value_refs
            if (ref.document_id, ref.revision_id) == owner_key
        }
        matched_slots = {
            slot
            for slot in ("actual", "forecast", "consensus")
            if f"macro_{slot}" in fields
            and values == {normalized_numeric_literal(str(fields[f"macro_{slot}"]))}
        }
        slot_for_status = (
            {"actual"}
            if fact.status == "actual"
            else {"forecast", "consensus"}
            if fact.status == "forecast"
            else set()
        )
        eligible_slots = matched_slots & slot_for_status
        if eligible_slots:
            statuses = {
                str(fields.get(f"macro_{slot}_status", fields.get("macro_status", "unknown")))
                for slot in eligible_slots
            }
            if fact.status not in statuses or not fact.status_refs:
                raise ContextEvidenceError("context.status_unbound")
            for component in ("metric_refs", "unit_refs", "period_refs"):
                expected_values = {
                    normalized_context_literal(str(fields[key]))
                    for key in component_fields[component]
                    if key in fields
                }
                if expected_values and any(
                    normalized_context_literal(resolve_context_ref(ref, documents))
                    not in expected_values
                    for ref in getattr(fact, component)
                ):
                    raise ContextEvidenceError("context.fact_invalid")
            for ref in fact.status_refs:
                field = metadata_ref_field(ref, documents)
                if field is not None and field not in status_fields | {
                    f"macro_{slot}_status" for slot in eligible_slots
                }:
                    raise ContextEvidenceError("context.status_unbound")
            continue
        if fact.status == "actual" and "macro_actual" in fields:
            raise ContextEvidenceError("context.fact_invalid")
        declared = {str(fields[key]).strip().casefold() for key in status_fields if key in fields}
        if declared and (
            declared != {fact.status}
            or not any(
                (ref.document_id, ref.revision_id) == owner_key
                and metadata_ref_field(ref, documents) in status_fields
                for ref in fact.status_refs
            )
        ):
            raise ContextEvidenceError("context.status_unbound")


def _validate_literal_associations(draft: ContextEventDraft, lookup: ContextLookup) -> None:
    """Plain source spans must form one subject/metric/status/unit/period assertion."""
    validate_fact_associations(draft.facts, lookup)


def validate_fact_associations(facts: tuple[ContextFactDraft, ...], lookup: ContextLookup) -> None:
    """Used by both event normalization and qualified structured-slot mapping."""
    labels = {
        field: {
            resolve_context_ref(ref, lookup).casefold()
            for fact in facts
            for ref in getattr(fact, field)
        }
        for field in ("subject_refs", "metric_refs", "unit_refs", "period_refs")
    }
    markers = {marker: status for status, words in _STATUS_MARKERS.items() for marker in words}
    for fact in facts:
        if fact.value_kind != "numeric":
            continue
        for value_ref in fact.value_refs:
            if metadata_ref_field(value_ref, lookup) is not None:
                continue
            doc = lookup[(value_ref.document_id, value_ref.revision_id)]
            chunk = next(c for c in doc.chunks if c.chunk_id == value_ref.chunk_id)
            before = [
                m.end() for m in SOURCE_STATEMENT_BREAK.finditer(chunk.text[: value_ref.start])
            ]
            start = max(before, default=0)
            ending = SOURCE_STATEMENT_BREAK.search(chunk.text[value_ref.end :])
            end = value_ref.end + ending.start() if ending else len(chunk.text)
            clause = chunk.text[start:end].casefold()
            offset = value_ref.start - start
            statuses = [
                (abs(m.start() - offset), status)
                for marker, status in markers.items()
                for m in re.finditer(r"(?<![a-z])" + re.escape(marker) + r"(?![a-z])", clause)
            ]
            if not fact.status_refs or not statuses:
                raise ContextEvidenceError("context.status_unbound")
            nearest = min(distance for distance, _ in statuses)
            if fact.status not in {status for distance, status in statuses if distance == nearest}:
                raise ContextEvidenceError("context.status_unbound")
            for field, values in labels.items():
                expected = {
                    resolve_context_ref(ref, lookup).casefold() for ref in getattr(fact, field)
                }
                occurrences = [
                    (abs(m.start() - offset), label)
                    for label in values
                    for m in re.finditer(re.escape(label), clause)
                ]
                if not expected:
                    continue
                if not occurrences:
                    # Issuer may be established only in the title of a single-company release.
                    if field == "subject_refs":
                        continue
                    raise ContextEvidenceError("context.fact_invalid")
                nearest = min(distance for distance, _ in occurrences)
                if not expected & {label for distance, label in occurrences if distance == nearest}:
                    raise ContextEvidenceError("context.fact_invalid")


def normalized_numeric_literal(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().replace(",", "")


def normalized_context_literal(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _metadata_value_spans(text: str) -> dict[str, tuple[int, int]]:
    """Coordinates in the exact transmitted metadata JSON, including JSON escapes."""
    try:
        fields = json.loads(text)
        spans: dict[str, tuple[int, int]] = {}
        for key, value in fields.items():
            prefix = json.dumps(key) + ":"
            encoded = json.dumps(value, ensure_ascii=False)
            literal = encoded[1:-1] if isinstance(value, str) else encoded
            start = text.index(prefix) + len(prefix) + int(isinstance(value, str))
            spans[str(key)] = (start, start + len(literal))
        return spans
    except (ValueError, AttributeError):
        return {}


def metadata_ref_field(ref: ContextRef, documents: ContextLookup) -> str | None:
    doc = documents[(ref.document_id, ref.revision_id)]
    chunk = next(chunk for chunk in doc.chunks if chunk.chunk_id == ref.chunk_id)
    if chunk.source_locator != "source_metadata":
        return None
    for key, span in _metadata_value_spans(chunk.text).items():
        if (ref.start, ref.end) == span:
            return key
    raise ContextEvidenceError("context.fact_invalid")


def parse_context_classification(
    stdout: str,
    documents: Sequence[EventContextDocument],
    *,
    observed_at: datetime,
    required_item_ids: frozenset[int] = frozenset(),
) -> ContextClassificationResult:
    if len(stdout.encode("utf-8")) > 128 * 1024:
        raise ContextEvidenceError("context.invalid_schema")
    try:
        result = ContextClassificationResult.model_validate_json(stdout)
    except ValidationError:
        raise ContextEvidenceError("context.invalid_schema") from None
    for draft in result.events:
        validate_context_event(draft, documents, observed_at=observed_at)
        if any(not fact.status_refs for fact in draft.facts):
            raise ContextEvidenceError("context.status_unbound")
    assigned = {i for draft in result.events for i in draft.item_ids}
    if not required_item_ids <= assigned:
        raise ContextEvidenceError("context.required_missing")
    for item_id in required_item_ids:
        owner = documents[item_id - 1]
        lookup = context_lookup(documents)
        has_typed_actual = any(
            chunk.source_locator == "source_metadata" and '"macro_actual":' in chunk.text
            for chunk in owner.chunks
        )
        if not any(
            fact.status == "actual"
            and fact.status_refs
            and fact.metric_refs
            and fact.unit_refs
            and fact.period_refs
            and any(ref.document_id == owner.document_id for ref in fact.value_refs)
            and (
                not has_typed_actual
                or any(
                    ref.document_id == owner.document_id
                    and metadata_ref_field(ref, lookup) == "macro_actual"
                    for ref in fact.value_refs
                )
            )
            for draft in result.events
            if item_id in draft.item_ids
            for fact in draft.facts
        ):
            raise ContextEvidenceError("context.required_missing")
    return result


def support_vector(
    draft: ContextEventDraft, documents: Sequence[EventContextDocument], *, baseline_available: bool
) -> EventSupportVector:
    if max(draft.item_ids) > len(documents):
        raise ContextEvidenceError("context.item_mismatch")
    docs = tuple(documents[i - 1] for i in draft.item_ids)
    owners = _validate_owners(draft, documents)
    for ref in event_context_refs(draft):
        if (ref.document_id, ref.revision_id) not in owners:
            raise ContextEvidenceError("context.item_mismatch")
        resolve_context_ref(ref, docs)
    for fact in draft.facts:
        validate_context_fact(fact, context_lookup(docs))
    facts: Literal["complete", "limited", "missing"] = "complete"
    reasons: list[ContextReason] = []
    if not draft.facts:
        facts = "missing"
        reasons.append("facts.required_missing")
    elif any(doc.evidence_budget_limited for doc in docs) or any(
        not fact.status_refs
        or (fact.value_kind == "numeric" and (not fact.unit_refs or not fact.period_refs))
        for fact in draft.facts
    ):
        facts = "limited"
        reasons.append("facts.content_shallow")
    required = {
        "monetary_policy": {"decision"},
        "earnings_result": {"result"},
        "product_service": {"launch", "status_change"},
        "public_statement": {"statement"},
    }.get(draft.event_kind, {"agreement", "result", "status_change", "decision"})
    if draft.facts and not any(
        fact.predicate in required
        and (draft.event_kind != "earnings_result" or fact.status == "actual")
        for fact in draft.facts
    ):
        facts = "limited"
        reasons.append("facts.required_missing")
    points = tuple(point for doc in docs for point in (doc.time.occurred_at, doc.time.announced_at))
    time: Literal["exact", "date", "publication_only", "unknown"] = "unknown"
    if any(point.precision == "exact" for point in points):
        time = "exact"
    elif any(point.precision == "date" for point in points):
        time = "date"
    elif any(doc.time.published_at.precision != "unknown" for doc in docs):
        time = "publication_only"
    if time in {"publication_only", "unknown"}:
        reasons.append("time.event_unknown")
    if not baseline_available:
        reasons.append("history.unavailable")
    locator: Literal["complete", "missing"] = (
        "complete" if all(doc.url for doc in docs) else "missing"
    )
    if locator == "missing":
        reasons.append("source.locator_missing")
    if not draft.meaning_refs:
        reasons.append("meaning.ref_missing")
    if not draft.reaction_refs:
        reasons.append("reaction.ref_missing")
    return EventSupportVector(
        facts=facts,
        time=time,
        novelty="known" if baseline_available else "unknown",
        locator=locator,
        reason_codes=tuple(reasons),
    )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class ContextPromptBuffer:
    text: str
    documents: tuple[EventContextDocument, ...]
    item_ids: tuple[int, ...]
    deferred_item_ids: tuple[int, ...]
    required_prompt_item_ids: frozenset[int]


def build_context_prompt_buffer(
    documents: Sequence[EventContextDocument],
    *,
    required_item_ids: frozenset[int] = frozenset(),
    preferred_item_ids: frozenset[int] = frozenset(),
    assertion_hints: bool = False,
    max_bytes: int = STAGE_ONE_CONTEXT_BYTES,
) -> ContextPromptBuffer:
    """Reserve required facts, share news slots, then fill with reference rows."""
    if (
        not 0 < max_bytes <= STAGE_ONE_CONTEXT_BYTES
        or len(documents) > 96
        or any(not 1 <= i <= len(documents) for i in required_item_ids | preferred_item_ids)
    ):
        raise ContextEvidenceError("context.budget_exhausted")
    preferred: dict[str, list[int]] = {}
    for i in sorted(preferred_item_ids - required_item_ids):
        preferred.setdefault(documents[i - 1].source_name, []).append(i)
    news_order = [
        group[offset]
        for offset in range(max(map(len, preferred.values()), default=0))
        for group in preferred.values()
        if offset < len(group)
    ]
    ordered = [
        *sorted(required_item_ids),
        *news_order,
        *(
            i
            for i in range(1, len(documents) + 1)
            if i not in required_item_ids | preferred_item_ids
        ),
    ]
    rows: list[dict[str, object]] = []
    selected: list[int] = []
    counts: Counter[str] = Counter()
    for i in ordered:
        source = documents[i - 1].source_name
        if counts[source] >= 24:
            if i in required_item_ids:
                raise ContextEvidenceError("context.budget_exhausted")
            continue
        doc = documents[i - 1]
        metadata_spans = [
            {
                "chunk_id": chunk.chunk_id,
                "fields": {
                    key: span
                    for key, span in _metadata_value_spans(chunk.text).items()
                    if 0 < span[1] - span[0] <= 240 and chunk.text[span[0] : span[1]].strip()
                },
            }
            for chunk in doc.chunks
            if chunk.source_locator == "source_metadata"
        ]
        row = {
            "item_id": len(rows) + 1,
            "context": doc.model_dump(mode="json"),
            "metadata_spans": metadata_spans,
        }
        if assertion_hints:
            from investo._internal.event_text_proof import assertion_span_hints

            row["assertion_hints"] = [
                {"chunk_id": chunk.chunk_id, "frames": frames}
                for chunk in doc.chunks
                if chunk.source_locator != "source_metadata"
                and (frames := assertion_span_hints(chunk.text))
            ]
        proposed = _json({"schema_version": 3, "documents": [*rows, row]})
        if len(proposed.encode("utf-8")) > max_bytes:
            if i in required_item_ids:
                raise ContextEvidenceError("context.budget_exhausted")
            continue
        rows.append(row)
        selected.append(i)
        counts[source] += 1
    return ContextPromptBuffer(
        text=_json({"schema_version": 3, "documents": rows}),
        documents=tuple(documents[i - 1] for i in selected),
        item_ids=tuple(selected),
        deferred_item_ids=tuple(i for i in range(1, len(documents) + 1) if i not in selected),
        required_prompt_item_ids=frozenset(
            n + 1 for n, i in enumerate(selected) if i in required_item_ids
        ),
    )


@dataclass(frozen=True, slots=True)
class ProtectedContextBuffer:
    text: str
    event_indices: tuple[int, ...]
    deferred_event_indices: tuple[int, ...]
    refs: tuple[ContextRef, ...]
    drafts: tuple[ContextEventDraft, ...]


def build_protected_context_buffer(
    drafts: Sequence[ContextEventDraft],
    documents: Sequence[EventContextDocument],
    *,
    required_event_indices: frozenset[int] = frozenset(),
    extra_required_refs: Mapping[int, tuple[ContextRef, ...]] | None = None,
    max_bytes: int = STAGE_TWO_CONTEXT_BYTES,
) -> ProtectedContextBuffer:
    """Whole-event deferral, optional-role pruning; never trim required spans."""
    if len(drafts) > 5 or any(not 0 <= i < len(drafts) for i in required_event_indices):
        raise ContextEvidenceError("context.budget_exhausted")
    if max_bytes not in (16384, 49152):
        raise ContextEvidenceError("context.budget_exhausted")
    lookup = context_lookup(documents)
    selected: dict[int, ContextEventDraft] = {}
    refs_by_event: dict[int, tuple[ContextRef, ...]] = {}
    optional_fields = (
        "meaning_refs",
        "reaction_refs",
        "background_refs",
        "comparison_refs",
        "follow_up_refs",
    )

    def payload() -> tuple[str, tuple[ContextRef, ...]]:
        def compact(value: object) -> object:
            if isinstance(value, dict):
                if set(value) == {"document_id", "revision_id", "chunk_id", "start", "end"}:
                    return event_digest(value)[:24]
                return {key: compact(child) for key, child in value.items()}
            if isinstance(value, list):
                return [compact(child) for child in value]
            return value

        spans: dict[str, dict[str, object]] = {}
        rows: list[dict[str, object]] = []
        all_refs: list[ContextRef] = []
        for index in sorted(selected):
            refs = refs_by_event[index]
            ids: list[str] = []
            for ref in refs:
                key = event_digest(ref.model_dump(mode="json"))[:24]
                ids.append(key)
                spans[key] = {
                    "ref": ref.model_dump(mode="json"),
                    "text": resolve_context_ref(ref, lookup),
                }
            rows.append(
                {
                    "event_index": index,
                    "draft": compact(selected[index].model_dump(mode="json")),
                    "ref_ids": ids,
                }
            )
            all_refs.extend(refs)
        return _json(
            {
                "schema_version": 3,
                "ref_format": "draft refs are span IDs; output uses spans[id].ref",
                "events": rows,
                "spans": spans,
            }
        ), tuple(dict.fromkeys(all_refs))

    # Reserve essential identity, facts and source times for all mandatory events
    # before any optional evidence can spend the shared budget.
    for index in sorted(range(len(drafts)), key=lambda i: (i not in required_event_indices, i)):
        draft = drafts[index]
        _validate_owners(draft, documents)
        for fact in draft.facts:
            validate_context_fact(fact, lookup)
        for ref in (extra_required_refs or {}).get(index, ()):
            if (ref.document_id, ref.revision_id) not in _validate_owners(draft, documents):
                raise ContextEvidenceError("context.item_mismatch")
            resolve_context_ref(ref, lookup)
        essential = tuple(
            dict.fromkeys(
                (
                    *event_context_refs(draft, optional=False),
                    *((extra_required_refs or {}).get(index, ())),
                    *(
                        ref
                        for i in draft.item_ids
                        for point in (
                            documents[i - 1].time.occurred_at,
                            documents[i - 1].time.announced_at,
                        )
                        for ref in point.source_refs
                    ),
                )
            )
        )
        selected[index] = draft.model_copy(update={name: () for name in optional_fields})
        refs_by_event[index] = essential
        if len(payload()[0].encode("utf-8")) > max_bytes:
            del selected[index]
            del refs_by_event[index]
            if index in required_event_indices:
                raise ContextEvidenceError("context.budget_exhausted")

    # Preserve meaning and reaction before spending bytes on lower-priority roles.
    for name in optional_fields:
        for index in sorted(selected):
            for ref in getattr(drafts[index], name):
                previous = selected[index]
                old_refs = refs_by_event[index]
                selected[index] = previous.model_copy(
                    update={name: (*getattr(previous, name), ref)}
                )
                refs_by_event[index] = tuple(dict.fromkeys((*old_refs, ref)))
                if len(payload()[0].encode("utf-8")) > max_bytes:
                    selected[index] = previous
                    refs_by_event[index] = old_refs
    text, retained_refs = payload()
    return ProtectedContextBuffer(
        text=text,
        event_indices=tuple(sorted(selected)),
        deferred_event_indices=tuple(i for i in range(len(drafts)) if i not in selected),
        refs=retained_refs,
        drafts=tuple(selected[i] for i in sorted(selected)),
    )
