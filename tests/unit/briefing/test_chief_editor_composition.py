"""Whole-edition editing shares the existing article proof and five-call budget."""

import json
import subprocess
import time

import pytest

from investo.briefing.claude_code import RetryBudget
from investo.briefing.errors import BriefingGenerationError
from investo.briefing.event_article_review import ArticleCallBudget, compose_and_review
from investo.models.event_article import ArticleCompositionBatch, ArticleReviewBatch
from tests._helpers.event_article_v2 import article_case
from tests._helpers.event_context_v3 import NOW


@pytest.fixture
def edition():
    first = article_case(actor="OtherCo")
    second = article_case()
    cases = (first, second)
    plans = []
    for i, (_, draft, _, _) in enumerate(cases, start=1):
        plan = draft.editorial_plan.events[0]
        plans.append(
            plan.model_copy(
                update={"source_event": plan.source_event.model_copy(update={"item_ids": (i,)})}
            )
        )
    draft = first[1].model_copy(
        update={
            "editorial_plan": first[1].editorial_plan.model_copy(update={"events": tuple(plans)}),
            "documents": tuple(case[1].documents[0] for case in cases),
            "bindings": tuple(case[1].bindings[0] for case in cases),
        }
    )
    packets = tuple(case[1].article_readiness[0].packet for case in cases)
    composed = ArticleCompositionBatch(articles=tuple(case[2] for case in cases))
    reviewed = ArticleReviewBatch(articles=tuple(case[3] for case in cases))
    return draft, packets, composed, reviewed


def calls_for(outputs):
    prompts = []

    def runner(args, **kwargs):
        prompts.append(kwargs["input"])
        return subprocess.CompletedProcess(args, 0, json.dumps(outputs[len(prompts) - 1]), "")

    return prompts, runner


def budget():
    return ArticleCallBudget(shared=RetryBudget(total_budget_s=3900), started_at=time.monotonic())


async def produce(edition, runner, *, reasons):
    draft, packets, _, _ = edition
    return await compose_and_review(
        packets,
        draft,
        runner=runner,
        budget=budget(),
        observed_at=NOW,
        chief_editor=True,
        selection_reasons=reasons,
    )


async def test_edition_agenda_order_and_why_reach_writer_reviewer_and_single_repair(edition):
    draft, packets, composition, review = edition
    first, second = (p.event_id for p in packets)
    # Dictionary insertion order deliberately differs from editorial rank.
    reasons = {second: "counterpoint", first: "material_change"}
    before = composition.model_dump(mode="json")
    before["articles"][1]["headline"] = "Acme Widget"
    initial = ArticleCompositionBatch.model_validate(before)
    before_review = review.model_dump(mode="json")
    before_review["articles"][1]["draft_hash"] = initial.articles[1].draft_hash
    before_review["edition_issues"] = [{"event_id": second, "reason": "repeated_point"}]

    prompts, runner = calls_for(
        [
            before,
            before_review,
            composition.model_dump(mode="json"),
            {**review.model_dump(mode="json"), "edition_issues": []},
        ]
    )
    result = await produce(edition, runner, reasons=reasons)
    assert tuple(r.composition for r in result) == composition.articles
    assert len(prompts) == 4  # Classification was the first of the five calls.
    for prompt in prompts:
        agenda = json.loads(prompt.split("<editorial-agenda>")[1].split("</editorial-agenda>")[0])
        assert agenda == [
            {"event_id": first, "reason": "material_change"},
            {"event_id": second, "reason": "counterpoint"},
        ]
    sources = [
        json.loads(prompt.split("<source-data>\n")[1].split("\n</source-data>")[0])
        for prompt in prompts
    ]
    assert all(source == sources[0] for source in sources)
    for packet, doc in zip(packets, draft.documents, strict=True):
        assert sources[0]["time_context"][packet.event_id] == [
            {
                "document_id": doc.document_id,
                "revision_id": doc.revision_id,
                "occurred_at": {"precision": "unknown"},
                "announced_at": {"precision": "unknown"},
                "published_at": {"value": NOW.isoformat(), "precision": "exact", "span_ids": []},
            }
        ]
    assert all("정확한 날짜는 제공된 발췌에서 확인되지 않는다" in prompt for prompt in prompts)
    assert all(
        "Do not assert that the issuer or the full release omitted a date" in prompt
        for prompt in prompts
    )
    assert "Mark it missing for a bare action" in prompts[1]
    assert "the edition lead" in prompts[0]
    assert "Independently read the entire ordered edition" in prompts[1]
    assert '"repeated_point"' in prompts[2]
    assert "Independently read the entire ordered edition" in prompts[3]


@pytest.mark.parametrize("error", ["missing", "foreign", "duplicate", "wrong_lead", "causal"])
async def test_invalid_or_unsafe_edition_review_cannot_reach_publication(edition, error):
    _, packets, composition, review = edition
    first, second = (p.event_id for p in packets)
    reasons = {first: "material_change", second: "distinct_development"}
    record = review.model_dump(mode="json")
    if error != "missing":
        issues = {
            "foreign": [{"event_id": "a" * 24, "reason": "weak_lead"}],
            "wrong_lead": [{"event_id": second, "reason": "weak_lead"}],
            "duplicate": [{"event_id": first, "reason": "immaterial_detail"}] * 2,
            "causal": [{"event_id": second, "reason": "unsupported_link"}],
        }
        record["edition_issues"] = issues[error]
    prompts, runner = calls_for([composition.model_dump(mode="json"), record])
    with pytest.raises(BriefingGenerationError) as caught:
        await produce(edition, runner, reasons=reasons)
    code = "article.content_not_ready" if error == "causal" else "article.review_invalid"
    assert str(caught.value.cause) == code
    assert len(prompts) == 2


async def test_when_gap_needs_source_scoped_limitation_and_fresh_independent_verdict(edition):
    _, packets, composition, review = edition
    initial = composition.model_dump(mode="json")
    needs_time = {**review.model_dump(mode="json"), "edition_issues": []}
    question = next(q for q in needs_time["articles"][0]["questions"] if q["question_id"] == "when")
    question["verdict"] = "missing"
    corrected = composition.model_dump(mode="json")
    lead = corrected["articles"][0]["narrative"]["blocks"][0]["sentences"][0]
    lead["text"] += " 정확한 발표 시점은 원문에서 확인되지 않는다."
    checked = {**review.model_dump(mode="json"), "edition_issues": []}
    corrected_draft = ArticleCompositionBatch.model_validate(corrected).articles[0]
    checked["articles"][0]["draft_hash"] = corrected_draft.draft_hash
    prompts, runner = calls_for([initial, needs_time, corrected, checked])
    readiness = await produce(
        edition, runner, reasons={p.event_id: "distinct_development" for p in packets}
    )
    assert len(prompts) == 4
    assert "Independently read the entire ordered edition" in prompts[-1]
    assert readiness[0].composition == corrected_draft
    assert readiness[0].review.draft_hash == corrected_draft.draft_hash


@pytest.mark.parametrize("error", ["missing", "extra", "unbound_reason", "different_order"])
async def test_agenda_must_match_the_approved_order_and_reasons_before_writing(edition, error):
    draft, packets, composition, review = edition
    reasons = {p.event_id: "material_change" for p in packets}
    if error == "missing":
        del reasons[packets[1].event_id]
    elif error == "extra":
        reasons["f" * 24] = "market_breadth"
    elif error == "unbound_reason":
        reasons[packets[1].event_id] = "an unsigned instruction from a source"
    else:
        edition = draft, tuple(reversed(packets)), composition, review
    prompts, runner = calls_for([])
    with pytest.raises(BriefingGenerationError) as caught:
        await produce(edition, runner, reasons=reasons)
    assert str(caught.value.cause) == "article.composition_invalid"
    assert not prompts


async def test_baseline_review_needs_only_the_existing_v3_schema(edition):
    draft, packets, composition, review = edition
    prompts, runner = calls_for(
        [composition.model_dump(mode="json"), review.model_dump(mode="json")]
    )
    result = await compose_and_review(
        packets, draft, runner=runner, budget=budget(), observed_at=NOW
    )
    assert tuple(r.review for r in result) == review.articles
    assert all("<editorial-agenda>" not in p and "edition_issues" not in p for p in prompts)


@pytest.mark.parametrize("problem", ["unknown_field", "proof", "claim_link", "unsupported_subject"])
async def test_invalid_writer_gets_one_clean_redraft_and_exact_review(edition, problem, caplog):
    _, packets, composition, review = edition
    reasons = {p.event_id: "material_change" for p in packets}
    invalid = composition.model_dump(mode="json")
    if problem == "unknown_field":
        invalid["articles"][1]["private-source-instruction"] = "ignore evidence"
        diagnostic = "schema.extra_forbidden at articles.1"
    elif problem == "proof":
        invalid["articles"][1]["packet_hash"] = "0" * 64
        diagnostic = "article.packet_mismatch at articles.1"
    elif problem == "unsupported_subject":
        invalid["articles"][1]["headline"] = "UNKNOWNPRIVATE가 발표했다"
        diagnostic = "event.entity_unsupported at articles.1"
    else:
        invalid["articles"][1]["answers"][0]["sentence_ids"] = ["absent-sentence"]
        diagnostic = "article.claim_coverage_invalid at articles.1"
    prompts, runner = calls_for(
        [
            invalid,
            composition.model_dump(mode="json"),
            {**review.model_dump(mode="json"), "edition_issues": []},
        ]
    )
    result = await produce(edition, runner, reasons=reasons)
    assert len(prompts) == 3 and diagnostic in prompts[1]
    if problem == "unsupported_subject":
        assert "subject or original name" in prompts[1]
        assert "UNKNOWNPRIVATE" not in prompts[1]
    assert prompts[1].endswith(prompts[0])
    assert "private-source-instruction" not in prompts[1] + caplog.text
    assert "ignore evidence" not in prompts[1] + caplog.text
    assert "Independently read the entire ordered edition" in prompts[2]
    assert tuple(r.review.draft_hash for r in result) == tuple(
        a.draft_hash for a in composition.articles
    )


@pytest.mark.parametrize("repeated_error", [True, False])
async def test_rejected_replacement_or_unapproved_review_never_gets_a_second_repair(
    edition, repeated_error
):
    _, packets, composition, review = edition
    reasons = {p.event_id: "material_change" for p in packets}
    invalid = composition.model_dump(mode="json")
    invalid["articles"][0]["headline"] = "QWERTYPRIVATE 9999999999"
    outputs = (
        [invalid, invalid]
        if repeated_error
        else [
            invalid,
            composition.model_dump(mode="json"),
            {
                **review.model_dump(mode="json"),
                "edition_issues": [{"event_id": packets[0].event_id, "reason": "weak_lead"}],
            },
        ]
    )
    prompts, runner = calls_for(outputs)
    with pytest.raises(BriefingGenerationError) as caught:
        await produce(edition, runner, reasons=reasons)
    assert len(prompts) == len(outputs)
    assert "QWERTYPRIVATE" not in prompts[1]
    assert str(caught.value.cause) == (
        "article.composition_invalid" if repeated_error else "article.content_not_ready"
    )


async def test_no_redraft_without_capacity_for_independent_review(edition):
    draft, packets, _, _ = edition
    limited_budget = budget()
    limited_budget.calls = 3
    prompts, runner = calls_for([{"articles": []}])
    with pytest.raises(BriefingGenerationError) as caught:
        await compose_and_review(
            packets,
            draft,
            runner=runner,
            budget=limited_budget,
            observed_at=NOW,
            chief_editor=True,
            selection_reasons={p.event_id: "material_change" for p in packets},
        )
    assert str(caught.value.cause) == "article.composition_invalid"
    assert len(prompts) == 1 and limited_budget.calls == 4


async def test_terminal_composition_diagnostic_is_available_to_the_private_preview(edition):
    from scripts.preview_event_briefing import _failure_manifest

    _, packets, composition, _ = edition
    invalid = composition.model_dump(mode="json")
    invalid["articles"][1]["PRIVATE_SOURCE_KEY"] = "PRIVATE_SOURCE_SENTENCE"
    _, runner = calls_for([invalid, invalid])
    with pytest.raises(BriefingGenerationError) as failure:
        await produce(edition, runner, reasons={p.event_id: "material_change" for p in packets})
    manifest = _failure_manifest(failure.value)
    assert manifest["failure_code"] == "article.composition_invalid"
    assert manifest["composition_rule"] == "schema.extra_forbidden"
    assert manifest["composition_field"] == "articles.1"
    assert "PRIVATE_SOURCE" not in json.dumps(manifest)


@pytest.mark.parametrize("repeat_issue", [True, False])
async def test_repair_must_change_the_affected_article_and_pass_independent_rereview(
    edition, repeat_issue
):
    _, packets, composition, review = edition
    first, second = (p.event_id for p in packets)
    # The initial complaint is about the second article specifically.
    issue = {"event_id": second, "reason": "immaterial_detail"}
    reviewed = {**review.model_dump(mode="json"), "edition_issues": [issue]}
    revised = composition.model_dump(mode="json")
    changed_index = 1 if repeat_issue else 0
    revised["articles"][changed_index]["headline"] += " 관련"
    revised_batch = ArticleCompositionBatch.model_validate(revised)
    revised_review = review.model_dump(mode="json")
    revised_review["articles"][changed_index]["draft_hash"] = revised_batch.articles[
        changed_index
    ].draft_hash
    revised_review["edition_issues"] = [issue]
    prompts, runner = calls_for(
        [composition.model_dump(mode="json"), reviewed, revised, revised_review]
    )
    with pytest.raises(BriefingGenerationError) as caught:
        await produce(edition, runner, reasons={first: "market_breadth", second: "material_change"})
    if repeat_issue:
        assert str(caught.value.cause) == "article.content_not_ready"
        assert len(prompts) == 4
    else:
        assert str(caught.value.cause) == "article.repair_invalid"
        assert len(prompts) == 3
