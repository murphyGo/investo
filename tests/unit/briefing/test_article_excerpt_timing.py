import json
import subprocess
import time

import pytest

from investo._internal.event_article import validate_composition
from investo.briefing.claude_code import RetryBudget
from investo.briefing.errors import BriefingGenerationError
from investo.briefing.event_article_review import ArticleCallBudget, compose_and_review
from investo.models.event_context import EventTimeValue
from tests._helpers.event_article_v2 import article_case
from tests._helpers.event_context_v3 import NOW

SOURCE = "Acme today announced its guidance."
SENTENCE = (
    "Acme의 발표 원문은 지침을 공개한 시점을 \u2018당일\u2019로 표현했으며, "
    "정확한 발표 날짜는 제공된 발췌에서 확인되지 않는다."
)


def timing_case(detail=SOURCE, text=SENTENCE, *, answer_when=True):
    _, draft, original, review = article_case(detail=detail)
    packet = draft.article_readiness[0].packet
    narrative = original.narrative
    sentence = narrative.sentences[1].model_copy(update={"text": text})
    blocks = (
        narrative.blocks[0],
        narrative.blocks[1].model_copy(update={"sentences": (sentence,)}),
    )
    composition = original.model_copy(
        update={
            "narrative": narrative.model_copy(update={"blocks": blocks}),
            "answers": tuple(
                a.model_copy(update={"sentence_ids": (sentence.sentence_id,)})
                if a.question_id == "when" and answer_when
                else a
                for a in original.answers
            ),
        }
    )
    return (
        draft,
        packet,
        composition,
        review.model_copy(update={"draft_hash": composition.draft_hash}),
    )


@pytest.mark.parametrize(
    ("detail", "text"),
    [
        (SOURCE, SENTENCE.replace("제공된 발췌에서 확인되지 않는다", "제시하지 않았다")),
        (SOURCE, SENTENCE.replace("제공된 발췌", "전체 발표문")),
        (SOURCE, SENTENCE.replace("발표 날짜", "발표 날짜은행")),
        (SOURCE, SENTENCE.replace("제공된 발췌에서 확인되지 않는다", "공개됐다")),
        (SOURCE, SENTENCE.replace("당일", "어제")),
        (SOURCE, SENTENCE.replace("날짜는", "날짜는 13일로")),
        ("Acme announced its guidance.", SENTENCE),
        ("Acme announced its guidance. Acme today traded shares.", SENTENCE),
        (SOURCE + " Washington, D.C., Dec. 2, 2026.", SENTENCE),
        (SOURCE + " 2026-12-02.", SENTENCE),
        (SOURCE + " 12월 2일.", SENTENCE),
        (SOURCE, SENTENCE.replace("Acme", "Unassigned")),
        (SOURCE, SENTENCE.replace("원문은", "은행은")),
        (SOURCE, SENTENCE.replace("Acme의 발표 원문은", "업체의 원문은 Acme의")),
    ],
)
def test_date_absence_needs_the_cited_role_date_word_and_limited_scope(detail, text):
    draft, packet, composition, _ = timing_case(detail, text)
    with pytest.raises(ValueError):
        validate_composition(composition, packet, draft, observed_at=NOW)


def test_excerpt_clause_cannot_override_a_known_event_date_or_an_unrelated_question():
    draft, packet, composition, _ = timing_case()
    doc = draft.documents[0]
    for role in ("announced_at", "occurred_at"):
        date_value = EventTimeValue(
            value=NOW, precision="exact", source_refs=(packet.allowed_refs[0],)
        )
        changed = draft.model_copy(
            update={
                "documents": (
                    doc.model_copy(update={"time": doc.time.model_copy(update={role: date_value})}),
                )
            }
        )
        with pytest.raises(ValueError, match=r"^event\.entity_unsupported$"):
            validate_composition(composition, packet, changed, observed_at=NOW)
    draft, packet, composition, _ = timing_case(answer_when=False)
    with pytest.raises(ValueError, match=r"^event\.entity_unsupported$"):
        validate_composition(composition, packet, draft, observed_at=NOW)


@pytest.mark.parametrize("supported", [True, False])
async def test_excerpt_timing_still_requires_an_independent_complete_article_review(supported):
    draft, packet, composition, review = timing_case()
    validate_composition(composition, packet, draft, observed_at=NOW)
    parsed = review.model_dump(mode="json")
    if not supported:
        parsed["claims"][1].update(verdict="contradicted", reason="time_changed")
    responses = iter(
        (
            {"articles": [composition.model_dump(mode="json")]},
            {"articles": [parsed], "edition_issues": []},
        )
    )

    def runner(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, json.dumps(next(responses)), "")

    task = compose_and_review(
        (packet,),
        draft,
        observed_at=NOW,
        runner=runner,
        budget=ArticleCallBudget(
            shared=RetryBudget(total_budget_s=3900), started_at=time.monotonic()
        ),
        chief_editor=True,
        selection_reasons={packet.event_id: "material_change"},
    )
    if supported:
        (ready,) = await task
        assert (
            ready.composition == composition and ready.review.draft_hash == composition.draft_hash
        )
    else:
        with pytest.raises(BriefingGenerationError) as failed:
            await task
        assert str(failed.value.cause) == "article.content_not_ready"
