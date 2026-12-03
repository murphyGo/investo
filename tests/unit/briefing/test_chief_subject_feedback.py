"""An editor gets claim-scoped repair coordinates without rejected draft text."""

import json
import subprocess
import time

import pytest

from investo.briefing.claude_code import RetryBudget
from investo.briefing.event_article_review import ArticleCallBudget, compose_and_review
from investo.models.event_article import ArticleCompositionBatch
from tests._helpers.event_article_v2 import article_case
from tests._helpers.event_context_v3 import NOW


@pytest.mark.parametrize("assigned_identity", [True, False])
async def test_subject_repair_locates_proof_and_retains_question_context(assigned_identity, caplog):
    _, draft, original, review = article_case()
    packet = draft.article_readiness[0].packet
    good = ArticleCompositionBatch(articles=(original,)).model_dump(mode="json")
    rejected = ArticleCompositionBatch(articles=(original,)).model_dump(mode="json")
    article = rejected["articles"][0]
    article["narrative"]["blocks"][1]["sentences"][0]["text"] = (
        "PrivateNeverEcho가 문서는 다루는 범위라고 설명했습니다."
    )
    if not assigned_identity:
        article["claims"][1]["attributed_actor_ref"] = (
            packet.passages[0].refs[0].model_dump(mode="json")
        )
    responses = [
        rejected,
        good,
        {"articles": [review.model_dump(mode="json")], "edition_issues": []},
    ]
    prompts = []

    def runner(args, **kwargs):
        prompts.append(kwargs["input"])
        return subprocess.CompletedProcess(args, 0, json.dumps(responses[len(prompts) - 1]), "")

    outputs = await compose_and_review(
        (packet,),
        draft,
        runner=runner,
        budget=ArticleCallBudget(
            shared=RetryBudget(total_budget_s=3900), started_at=time.monotonic()
        ),
        observed_at=NOW,
        chief_editor=True,
        selection_reasons={packet.event_id: "material_change"},
    )
    assert len(prompts) == 3
    repair = prompts[1].removesuffix(prompts[0])
    assert "at articles.0.narrative.blocks.1.sentences.0.text" in repair
    assert '"claim_index":1' in repair
    actor_idx = packet.allowed_refs.index(original.claims[1].attributed_actor_ref)
    if assigned_identity:
        assert f'"actor_allowed_ref_index":{actor_idx}' in repair
    else:
        assert '"actor_allowed_ref_index"' not in repair
    assert '"why":["narrative.blocks.1.sentences.0"]' in repair
    assert '"when":["narrative.blocks.0.sentences.0"]' in repair
    assert "PrivateNeverEcho" not in repair + caplog.text
    assert "actor_allowed_ref_index" not in caplog.text
    assert "Independently read the entire ordered edition" in prompts[2]
    assert outputs[0].composition == original
