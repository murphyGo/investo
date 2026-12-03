"""U201 editorial selection must survive the real v3 generator and finalizer."""

import json
import subprocess

import pytest

from investo.briefing.chief_editor import ChiefClassificationResult
from investo.briefing.editorial_plan import build_editorial_plan
from investo.briefing.event_input import select_event_input_items
from investo.briefing.generation_contract import GenerationInput
from investo.briefing.watchlist import WatchlistConfig
from investo.models.event_article import ArticleCompositionBatch, ArticleReviewBatch
from investo.models.event_config import EventExecutionConfig
from investo.models.event_context import ContextClassificationResult
from investo.orchestrator.event_preview import preview_event_briefing
from tests._helpers.event_article_v2 import article_case
from tests._helpers.event_context_v3 import NOW


@pytest.mark.asyncio
@pytest.mark.parametrize("chief", [False, True], ids=["existing-v3", "chief-editor"])
async def test_editor_order_reaches_reader_with_one_shared_pipeline(chief):
    # The chief prefers a company-specific new development to the systemic item.
    # Both policies see precisely the same two evidence documents.
    cases = (article_case(impact="company"), article_case(impact="systemic", actor="OtherCo"))
    items = tuple(case[0] for case in cases)
    target = cases[0][1].target_date
    ordered_items = select_event_input_items(items, target_date=target, article_v2=True)
    events = tuple(
        draft.editorial_plan.events[0].source_event.model_copy(
            update={"item_ids": (ordered_items.index(item) + 1,)}
        )
        for item, draft, _, _ in cases
    )
    if chief:
        selection = ChiefClassificationResult(
            schema_version=3,
            events=events,
            selection_reasons=("material_change", "counterpoint"),
            omitted_items=(),
        )
        expected = cases
        profile = "chief_editor"
    else:
        selection = ContextClassificationResult(schema_version=3, events=events)
        expected = cases[::-1]
        profile = "article_v2"
    review = ArticleReviewBatch(articles=tuple(case[3] for case in expected)).model_dump()
    if chief:
        review["edition_issues"] = []
    outputs = iter(
        [
            selection.model_dump_json(),
            ArticleCompositionBatch(articles=tuple(case[2] for case in expected)).model_dump_json(),
            json.dumps(review),
        ]
    )
    prompts = []
    observations = []

    def runner(args, **kwargs):
        prompts.append(kwargs["input"])
        return subprocess.CompletedProcess(args, 0, next(outputs), "")

    result = await preview_event_briefing(
        GenerationInput(
            target_date=target,
            segment="us-equity",
            items=items,
            event_observed_at=NOW,
            watchlist_config=WatchlistConfig(),
            event_generation_policy=EventExecutionConfig("preview", 3, profile=profile),
            match_editor_candidates=True,
            observe_editorial_plan=lambda plan, agenda: observations.append((plan, agenda)),
            runner=runner,
        )
    )
    assert len(prompts) == 3
    assert len(observations) == 1
    plan, agenda = observations[0]
    assert (agenda is not None) == chief
    sealed = result.finalized.documents[0]
    expected_ids = [case[2].event_id for case in expected]
    assert [p.event_id for p in plan.events] == expected_ids
    assert [e.event_id for e in sealed.edition_view.edition.events] == expected_ids
    first, second = [case[2].headline for case in expected]
    assert sealed.rendered_markdown.index(first) < sealed.rendered_markdown.index(second)
    assert "material_change" not in sealed.rendered_markdown


def test_protected_event_reserves_a_slot_without_overriding_article_order():
    cases = (article_case(), article_case(actor="OtherCo"))
    documents = tuple(case[1].documents[0] for case in cases)
    events = tuple(
        case[1].editorial_plan.events[0].source_event.model_copy(update={"item_ids": (i,)})
        for i, case in enumerate(cases, 1)
    )
    bindings = tuple(case[1].bindings[0] for case in cases)
    options = dict(required_item_ids=frozenset({2}), observed_at=NOW, chief_editor=True)
    plan, _, _ = build_editorial_plan(events, bindings, documents, **options)
    assert [p.event_id for p in plan.events] == [b.identity.event_id for b in bindings]
    reduced, _, _ = build_editorial_plan(events, bindings, documents, max_articles=1, **options)
    assert [p.event_id for p in reduced.events] == [bindings[1].identity.event_id]
    assert reduced.exclusions == ((bindings[0].identity.event_id, "budget_deferred"),)
    with pytest.raises(ValueError, match="budget_exhausted"):
        build_editorial_plan(
            events,
            bindings,
            documents,
            required_item_ids=frozenset({1, 2}),
            max_articles=1,
            observed_at=NOW,
            chief_editor=True,
        )


def test_chief_requires_private_v3_and_does_not_change_defaults():
    assert EventExecutionConfig.from_env({}) == EventExecutionConfig()
    env = {
        "INVESTO_EVENT_BRIEFING_MODE": "preview",
        "INVESTO_EVENT_DOCUMENT_SCHEMA": "3",
        "INVESTO_EVENT_GENERATION_PROFILE": "chief_editor",
    }
    cfg = EventExecutionConfig.from_env(env)
    cfg.validate_capabilities()
    with pytest.raises(ValueError, match="non-public"):
        cfg.validate_publication()
    with pytest.raises(ValueError, match="schema three"):
        EventExecutionConfig.from_env({**env, "INVESTO_EVENT_DOCUMENT_SCHEMA": "2"})
    with pytest.raises(ValueError, match="isolated"):
        EventExecutionConfig.from_env({**env, "INVESTO_EVENT_BRIEFING_MODE": "active"})


@pytest.mark.asyncio
@pytest.mark.parametrize("repair_succeeds", [True, False])
async def test_chief_status_correction_is_counted_and_cannot_publish_unproven_fact(repair_succeeds):
    from investo.briefing.errors import BriefingGenerationError

    item, draft, composition, review = article_case("domestic-equity")
    selection = ChiefClassificationResult(
        schema_version=3,
        events=(draft.editorial_plan.events[0].source_event,),
        selection_reasons=("material_change",),
        omitted_items=(),
    )
    invalid = selection.model_dump(mode="json")
    invalid["events"][0]["facts"][0]["status_refs"] = []
    responses = [
        json.dumps(invalid),
        selection.model_dump_json() if repair_succeeds else json.dumps(invalid),
        ArticleCompositionBatch(articles=(composition,)).model_dump_json(),
        json.dumps(
            {**ArticleReviewBatch(articles=(review,)).model_dump(mode="json"), "edition_issues": []}
        ),
    ]
    prompts = []

    def runner(args, **kwargs):
        prompts.append(kwargs["input"])
        return subprocess.CompletedProcess(args, 0, responses[len(prompts) - 1], "")

    request = GenerationInput(
        target_date=draft.target_date,
        segment="domestic-equity",
        items=(item,),
        event_observed_at=NOW,
        watchlist_config=WatchlistConfig(),
        event_generation_policy=EventExecutionConfig("preview", 3, profile="chief_editor"),
        runner=runner,
    )
    if repair_succeeds:
        result = await preview_event_briefing(request)
        assert [e.event_id for e in result.finalized.documents[0].edition_view.edition.events] == [
            composition.event_id
        ]
        assert result.generation.document.article_generation_trace.calls == len(prompts) == 4
    else:
        with pytest.raises(BriefingGenerationError) as failure:
            await preview_event_briefing(request)
        assert (
            failure.value.stage == "classification"
            and failure.value.attempt_count == len(prompts) == 2
        )
    assert "For every transmitted item_id" in prompts[0]
    assert "Correction scope: item IDs [1] only" in prompts[1]
    assert "For every transmitted item_id" not in prompts[1]
    assert (
        prompts[0].split("Transmitted context:\n")[1].split("\nRequired actual")[0]
        == prompts[1].split("Transmitted context:\n")[1].split("\nRequired actual")[0]
    )
    assert all(len(prompt.encode()) <= 32 * 1024 for prompt in prompts[:2])
