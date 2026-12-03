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
async def test_subject_repair_locates_proof_and_retains_question_context(
    assigned_identity, caplog, monkeypatch
):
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

    async def compose():
        return await compose_and_review(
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

    outputs = await compose()
    assert len(prompts) == 3
    repair = prompts[1].removesuffix(prompts[0])
    assert "at articles.0.narrative.blocks.1.sentences.0.text" in repair
    spans = json.loads(
        repair.split("<rejected-entity-spans>")[1].split("</rejected-entity-spans>")[0]
    )
    rejected_text = article["narrative"]["blocks"][1]["sentences"][0]["text"]
    assert [
        (s["kind"], rejected_text[s["start"] : s["end"]], s["word_index"], s["particle"])
        for s in spans
    ] == [
        ("korean_subject", "PrivateNeverEcho", 0, "가"),
        ("korean_subject", "문서", 1, "는"),
        ("korean_subject", "다루", 2, "는"),
        ("latin_identifier", "PrivateNeverEcho", 0, None),
    ]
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
    assert "rejected-entity-spans" not in caplog.text
    assert "Independently read the entire ordered edition" in prompts[2]
    assert outputs[0].composition == original

    # Exceed the annotated retry's budget by exactly one byte. The source
    # packet and the previous claim-scoped retry must remain available.
    padded = prompts[0] + " " * (64 * 1024 + 1 - len(prompts[1].encode()))
    monkeypatch.setattr(
        "investo.briefing.event_article_review.composition_prompt", lambda *a, **kw: padded
    )
    prompts.clear()
    assert (await compose())[0].composition == original
    assert len(prompts) == 3 and prompts[1].endswith(padded)
    assert "allowed_refs indices" in prompts[1] and "rejected-entity-spans" not in prompts[1]


def test_initial_name_feedback_uses_normalized_exact_span_and_keeps_the_original_gate():
    from investo._internal.event_v3_contract import ClaimEntityProofError, validate_claim
    from tests._helpers.event_context_v3 import ref

    source = "Acme noted Avery J. Vale and Riley K. Brook."
    _, draft, _, _ = article_case(detail=source)
    refs = (ref(draft.documents[0], source),)
    validate_claim("The Avery J. Vale", refs, draft)
    with pytest.raises(ClaimEntityProofError, match=r"^event\.entity_unsupported$") as caught:
        validate_claim("The   \uff21ve\u200bry J. Brook", refs, draft)
    assert [(s.kind, s.start, s.end, s.word_index) for s in caught.value.spans] == [
        ("initial_name", 4, 18, 1)
    ]


def test_every_unproved_entity_still_blocks_when_feedback_limit_is_full():
    from investo._internal.event_v3_contract import ClaimEntityProofError, validate_claim
    from tests._helpers.event_context_v3 import ref

    source = "Acme explained its decision."
    _, draft, _, _ = article_case(detail=source)
    refs = (ref(draft.documents[0], source),)
    with pytest.raises(ClaimEntityProofError) as rejected:
        validate_claim("Alpha Beta Gamma Delta Epsilon Zeta Eta", refs, draft)
    assert [s.word_index for s in rejected.value.spans] == list(range(6))
    with pytest.raises(ClaimEntityProofError):
        validate_claim("Acme Acme Acme Acme Acme Acme Eta", refs, draft)
