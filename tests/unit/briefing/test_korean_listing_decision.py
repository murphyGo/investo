"""A decision to ease a listing rule retains the full rule and its status."""

import pytest

from investo._internal.event_context import ContextEvidenceError, text_fact_frame
from investo._internal.event_text_proof import (
    assertion_span_hints,
    canonical_text_action,
    display_matches_frame,
    prove_text_assertion,
)
from tests.unit.briefing.test_approval_receipt_proof_v3 import source_fact

PREFIX = "(가람=예시통신) 나다라 기자 = "
ACTOR = "가람위원회"
RULE = "매출액 미달 시 시장에서 퇴출하는 상장유지 요건"
DECISION = "완화하기로 했다"
BODY = f"{ACTOR}가 {RULE}을 {DECISION}."


@pytest.mark.parametrize("prefix", ["", PREFIX])
@pytest.mark.parametrize("rule", ["상장폐지 요건", RULE])
@pytest.mark.parametrize("action", [DECISION, "완화하기로 했습니다"])
def test_decision_binds_owner_entire_rule_and_decision_but_not_execution(prefix, rule, action):
    body = f"{ACTOR}가 {rule}을 {action}."
    sentence = prefix + body
    text = "앞 문장입니다. " + sentence
    (hint,) = assertion_span_hints(text)
    for key, expected in (
        ("subject", ACTOR),
        ("value", rule),
        ("action", action),
        ("assertion", body),
    ):
        assert text[slice(*hint[key])] == expected
    fact, lookup = source_fact(text)
    frame = text_fact_frame(fact, lookup)
    assert frame is not None
    assert (frame.status, frame.predicate, frame.value) == ("actual", "decision", rule)
    assert canonical_text_action(frame.action) == DECISION
    assert display_matches_frame(body, frame)
    assert not display_matches_frame(body.replace(action, "완화했다"), frame)
    assert not display_matches_frame(body.replace(action, "보류하기로 했다"), frame)
    assert not display_matches_frame(body.replace(ACTOR, "다른거래소"), frame)
    if rule == RULE:
        assert not display_matches_frame(body.replace(rule, "상장유지 요건"), frame)
    with pytest.raises(ContextEvidenceError):
        text_fact_frame(fact.model_copy(update={"predicate": "status_change"}), lookup)


@pytest.mark.parametrize(
    "sentence",
    [
        BODY.replace(DECISION, "완화하지 않기로 했다"),
        BODY.replace(DECISION, "완화하기로 하지 않았다"),
        BODY.replace(DECISION, "완화하기로 했다는 주장을 부인했다"),
        BODY.replace(DECISION, "완화하기로 했다는 보도가 나왔다"),
        BODY.replace(DECISION, "완화 여부를 검토 중이다"),
        BODY.replace(DECISION, "완화 결정을 보류했다"),
        BODY.replace(DECISION, "완화하기로 할 예정이다"),
        BODY.replace(DECISION, "완화하기로 했다면"),
        BODY.replace(RULE, "승인될 경우 " + RULE),
        BODY.replace(ACTOR, "요청이 있다면 " + ACTOR),
        "관계자에 따르면 " + BODY,
        "소문에 따르면;\n" + BODY,
        "다른 기관은 “" + BODY.rstrip(".") + "”라고 전했다.",
        BODY[:-1] + "?",
    ],
)
def test_qualifiers_are_never_dropped_even_when_the_model_supplies_literal_offsets(sentence):
    assert not any(h["predicate"] == "decision" for h in assertion_span_hints(sentence))
    assert (
        prove_text_assertion(
            subject=ACTOR,
            action=DECISION,
            value=RULE,
            predicate="decision",
            status="actual",
            object_label="",
            assertion=sentence,
            status_proofs=(BODY,),
        )
        is None
    )


@pytest.mark.parametrize(
    ("field", "changed"),
    [
        ("value", "상장유지 요건"),
        ("subject", "나다라"),
        ("status", "forecast"),
        ("object_label", "별개 거래"),
        ("status_proofs", ("했다",)),
        ("status_proofs", ()),
    ],
)
def test_partial_or_mismatched_model_claim_cannot_reuse_the_decision(field, changed):
    fields = dict(
        subject=ACTOR,
        action=DECISION,
        value=RULE,
        predicate="decision",
        status="actual",
        object_label="",
        assertion=PREFIX + BODY,
        status_proofs=(BODY,),
    )
    fields[field] = changed
    assert prove_text_assertion(**fields) is None


@pytest.mark.parametrize("name", ["subject_refs", "predicate_refs", "object_refs", "status_refs"])
def test_identical_text_in_another_sentence_cannot_stand_in_for_a_decision_component(name):
    fact, lookup = source_fact(BODY + " " + BODY, selected_assertion=BODY)
    ref = (fact.value_refs if name == "object_refs" else getattr(fact, name))[0]
    offset = len(BODY) + 1
    replacement = ref.model_copy(update={"start": ref.start + offset, "end": ref.end + offset})
    with pytest.raises(ContextEvidenceError, match="status_unbound"):
        text_fact_frame(fact.model_copy(update={name: (replacement,)}), lookup)


@pytest.mark.parametrize(
    ("opening", "closing"), [("“", "”"), ('"', '"'), ("「", "」"), ("\u2018", "\u2019")]
)
def test_a_middle_sentence_in_a_quoted_or_denied_account_is_not_a_decision(opening, closing):
    text = f"부인된 주장이다. {opening}사전 합의가 있었다. {BODY} 곧 시행된다.{closing}"
    assert not assertion_span_hints(text)
    with pytest.raises(ContextEvidenceError, match="status_unbound"):
        source_fact(text, selected_assertion=BODY)


def test_separate_completed_quotation_does_not_disqualify_an_independent_decision():
    text = "담당자는 “이전 절차다”라고 설명했다. " + BODY
    assert any(h["predicate"] == "decision" for h in assertion_span_hints(text))
    fact, lookup = source_fact(text, selected_assertion=BODY)
    assert text_fact_frame(fact, lookup).action == DECISION


@pytest.mark.parametrize("closing", ['"', "'", "”", "」"])
def test_clipped_opening_quote_cannot_turn_a_reported_statement_into_a_direct_decision(closing):
    text = BODY + f" 다음에 시행된다.{closing}라고 주장했다."
    assert not assertion_span_hints(text)
    with pytest.raises(ContextEvidenceError, match="status_unbound"):
        source_fact(text, selected_assertion=BODY)
