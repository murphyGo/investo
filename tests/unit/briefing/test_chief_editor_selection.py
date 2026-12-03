"""Chief editorial choices share the evidence gates and account for the actual prompt."""

import json

import pytest

from investo.briefing.chief_editor import (
    parse_chief_classification,
    render_chief_classification_prompt,
)
from investo.briefing.event_context import ContextEvidenceError
from investo.briefing.event_identity import canonical_event_binding
from investo.briefing.event_prompt import render_context_classification_prompt
from tests._helpers.event_context_v3 import NOW, document, draft


def classification(events=(), reasons=(), omitted=()):
    return {
        "schema_version": 3,
        "events": [event.model_dump(mode="json") for event in events],
        "selection_reasons": list(reasons),
        "omitted_items": [{"item_id": item, "reason": reason} for item, reason in omitted],
    }


def test_selection_preserves_editor_order_and_binds_parent_ids_to_exact_sources():
    docs = (document("one"), document("two"), document("unused"))
    ordered = (draft(docs[1], 2), draft(docs[0], 1))
    result = parse_chief_classification(
        json.dumps(
            classification(ordered, ("market_breadth", "counterpoint"), [(3, "background_only")])
        ),
        docs,
        observed_at=NOW,
        required_item_ids=frozenset({1}),
    )
    bindings = tuple(
        canonical_event_binding(event, docs, (), observed_at=NOW, baseline_available=True)
        for event in ordered
    )
    agenda = result.bind_agenda(bindings, docs)
    assert agenda.document_keys == tuple((d.document_id, d.revision_id) for d in docs)
    assert [(entry.event_id, entry.item_ids, entry.reason) for entry in agenda.selected] == [
        (bindings[0].identity.event_id, (2,), "market_breadth"),
        (bindings[1].identity.event_id, (1,), "counterpoint"),
    ]
    assert agenda.omitted_items[0].item_id == 3
    assert agenda.omitted_items[0].reason == "background_only"
    with pytest.raises(ContextEvidenceError, match=r"context\.item_mismatch"):
        result.bind_agenda(tuple(reversed(bindings)), docs)


def test_zero_selection_requires_auditable_reasons_and_preserves_required_actual():
    docs = (document(), document("two"))
    payload = json.dumps(
        classification(omitted=[(1, "insufficient_evidence"), (2, "lower_priority")])
    )
    result = parse_chief_classification(payload, docs, observed_at=NOW)
    agenda = result.bind_agenda((), docs)
    assert not agenda.selected
    assert tuple(row.reason for row in agenda.omitted_items) == (
        "insufficient_evidence",
        "lower_priority",
    )
    with pytest.raises(ContextEvidenceError, match=r"context\.required_missing"):
        parse_chief_classification(payload, docs, observed_at=NOW, required_item_ids=frozenset({1}))


@pytest.mark.parametrize(
    ("reasons", "omitted", "code"),
    [
        ([], [(2, "lower_priority")], "context.item_mismatch"),
        (["market_breadth"], [], "context.item_mismatch"),
        (["market_breadth"], [(3, "lower_priority")], "context.item_mismatch"),
        (
            ["market_breadth"],
            [(2, "lower_priority"), (2, "lower_priority")],
            "context.item_mismatch",
        ),
        (
            ["market_breadth"],
            [(1, "lower_priority"), (2, "lower_priority")],
            "context.item_mismatch",
        ),
        (["claim_from_model"], [(2, "lower_priority")], "context.invalid_schema"),
        (["market_breadth"], [(2, "untrusted text")], "context.invalid_schema"),
        (["market_breadth"], [(True, "lower_priority")], "context.invalid_schema"),
        (["required_release"], [(2, "lower_priority")], "context.item_mismatch"),
    ],
)
def test_each_unselected_transmitted_item_must_have_one_closed_reason(reasons, omitted, code):
    docs = (document(), document("unused"))
    payload = classification([draft(docs[0])], reasons, omitted)
    with pytest.raises(ContextEvidenceError, match=code):
        parse_chief_classification(json.dumps(payload), docs, observed_at=NOW)


def test_editor_cannot_use_a_document_from_another_market_or_change_fact_status():
    docs = (document(),)
    payload = classification([draft(document("another-market"))], ["market_breadth"])
    with pytest.raises(ContextEvidenceError, match=r"context\.item_mismatch"):
        parse_chief_classification(json.dumps(payload), docs, observed_at=NOW)

    payload = classification([draft(docs[0])], ["material_change"])
    payload["events"][0]["facts"][0]["status_refs"] = []
    with pytest.raises(ContextEvidenceError, match=r"context\.status_unbound"):
        parse_chief_classification(json.dumps(payload), docs, observed_at=NOW)


def test_one_canonical_occurrence_cannot_take_two_agenda_positions():
    docs = (document(),)
    event = draft(docs[0])
    payload = classification([event, event], ["market_breadth", "distinct_development"])
    result = parse_chief_classification(json.dumps(payload), docs, observed_at=NOW)
    binding = canonical_event_binding(event, docs, (), observed_at=NOW, baseline_available=True)
    with pytest.raises(ContextEvidenceError, match=r"context\.item_mismatch"):
        result.bind_agenda((binding, binding), docs)


def test_chief_prompt_preserves_reference_rules_and_exposes_actual_output_contract():
    original = render_context_classification_prompt("DATA", segment="domestic-equity")
    prompt = render_chief_classification_prompt("DATA", segment="domestic-equity")
    assert original.endswith("Transmitted context:\nDATA")
    assert prompt.endswith("Transmitted context:\nDATA")
    assert "Recipient market: domestic-equity" in prompt
    assert "assertion_hints" in prompt
    assert "Required actual item" not in prompt  # appended by the shared runner
    schema = json.loads(prompt.split("JSON schema:\n")[1].split("\nTransmitted context:")[0])
    assert set(schema["required"]) == {
        "schema_version",
        "events",
        "selection_reasons",
        "omitted_items",
    }
    assert "selection_reasons" not in original


def test_malformed_or_oversized_response_fails_closed():
    for stdout in ("", "not JSON", " " * (128 * 1024 + 1), '{"schema_version":3,"events":[]}'):
        with pytest.raises(ContextEvidenceError, match=r"context\.invalid_schema"):
            parse_chief_classification(stdout, (), observed_at=NOW)


def test_unbound_optional_event_isolated_and_original_order_retained():
    docs = (document("first"), document("bad"), document("last"), document("omitted"))
    events = tuple(draft(doc, i) for i, doc in enumerate(docs[:3], 1))
    raw = classification(
        events, ("material_change", "counterpoint", "market_breadth"), ((4, "background_only"),)
    )
    raw["events"][1]["facts"][0]["status_refs"] = []
    result = parse_chief_classification(json.dumps(raw), docs, observed_at=NOW)
    assert result.events == (events[0], events[2])
    assert result.selection_reasons == ("material_change", "market_breadth")
    assert [(o.item_id, o.reason) for o in result.omitted_items] == [
        (4, "background_only"),
        (2, "insufficient_evidence"),
    ]


@pytest.mark.parametrize("repair_kind", ["fixed", "unproven", "omit_required", "out_of_scope"])
def test_scoped_correction_keeps_approved_sibling_and_protected_actual(repair_kind):
    from investo.briefing.chief_editor import ChiefStatusCorrectionError

    docs = (document("first"), document("required"))
    first, second = draft(docs[0]), draft(docs[1], 2)
    first_round = classification((first, second), ("counterpoint", "required_release"))
    first_round["events"][1]["facts"][0]["status_refs"] = []
    required = frozenset({2})
    with pytest.raises(ChiefStatusCorrectionError) as rejected:
        parse_chief_classification(
            json.dumps(first_round), docs, observed_at=NOW, required_item_ids=required
        )
    repair = rejected.value
    assert repair.item_ids == {2}
    assert "item IDs [2] only" in repair.feedback()
    response = classification((second,), ("required_release",))
    if repair_kind == "unproven":
        response["events"][0]["facts"][0]["status_refs"] = []
    elif repair_kind == "omit_required":
        response = classification(omitted=((2, "insufficient_evidence"),))
    elif repair_kind == "out_of_scope":
        response = classification((first,), ("material_change",))

    def parse():
        return parse_chief_classification(
            json.dumps(response),
            docs,
            observed_at=NOW,
            required_item_ids=required,
            correction=repair,
        )

    if repair_kind == "fixed":
        result = parse()
        assert result.events == (first, second)
        assert result.selection_reasons == ("counterpoint", "required_release")
    else:
        expected = {
            "unproven": "status_unbound",
            "omit_required": "required_missing",
            "out_of_scope": "item_mismatch",
        }
        with pytest.raises(ContextEvidenceError, match=expected[repair_kind]):
            parse()


def test_text_status_correction_suggests_only_validator_vocabulary():
    from investo._internal.event_text_proof import literal_action_examples
    from investo.briefing.chief_editor import ChiefStatusCorrectionError

    doc = document()
    row = classification((draft(doc),), ("material_change",))
    row["events"][0]["facts"][0].update(predicate="decision", value_kind="text", status_refs=[])
    with pytest.raises(ChiefStatusCorrectionError) as rejected:
        parse_chief_classification(json.dumps(row), (doc,), observed_at=NOW)
    guidance = rejected.value.feedback()
    assert "For decision/actual" in guidance
    assert ", ".join(literal_action_examples("decision", "actual")) in guidance
    assert "Never substitute these words into source text" in guidance
