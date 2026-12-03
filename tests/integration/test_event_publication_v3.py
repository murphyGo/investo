"""Real native archive, sidecar, ledgers and CAS over a local bare Git remote."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from datetime import timedelta

import pytest
from pydantic import HttpUrl

from investo._internal.data_limited_segment import build_data_limited_briefing
from investo.briefing.event_story import attach_story_follow_ups
from investo.briefing.generation_contract import GenerationInput
from investo.briefing.pipeline import generate_briefing_from_input
from investo.briefing.segments import build_segment_coverage
from investo.briefing.watchlist import WatchlistConfig
from investo.models.event_config import EventExecutionConfig
from investo.models.event_document import EventEditionDraft
from investo.models.public_notification import EventNotificationSummaryV3
from investo.models.publication import PublishReceipt
from investo.models.segments import CRYPTO
from investo.orchestrator import pipeline
from investo.orchestrator.event_publication import (
    load_event_v3_baseline,
    prepare_event_v3_publication,
)
from investo.orchestrator.event_story import STORY_LEDGER_PATH
from investo.publisher.event_archive_reader import read_published_event_edition
from investo.publisher.public_document import combine_sealed_market_bundles, finalize_public_bundle
from investo.publisher.publication_receipts import PublicationReceiptError
from tests._helpers.event_article_v2 import article_case
from tests._helpers.event_context_v3 import NOW
from tests._helpers.event_document_v3 import TARGET, native_case, native_context
from tests.integration.test_event_article_acceptance_u186 import responses
from tests.integration.test_event_publication_boundary import (
    FailingRunner,
    Repository,
    _git,
)
from tests.integration.test_event_publication_boundary import (
    repository as repository,
)


def prepared(repository: Repository):
    baseline = load_event_v3_baseline(
        target_date=TARGET, observed_at=NOW, baseline_sha=repository.baseline
    )
    item, draft = native_case()
    draft = attach_story_follow_ups(draft, (), observed_at=NOW)
    bundle = finalize_public_bundle({draft.segment: draft}, context=native_context((item, draft)))
    request, metadata = prepare_event_v3_publication(
        baseline, bundle, run_id="native-transaction", observed_at=NOW
    )
    return baseline, bundle, request, metadata


async def test_native_archive_projection_and_story_share_confirmed_commit(repository: Repository):
    _, bundle, request, metadata = prepared(repository)
    observed: list[PublishReceipt] = []
    paths = await pipeline._stage_publish_segments(
        {d.segment: d.payload for d in bundle.documents},
        TARGET,
        phase_one_complete=True,
        finalized_bundle=bundle,
        publication_request=request,
        transactional_metadata=metadata,
        publication_receipts=observed,
    )
    assert repository.head() == repository.remote_head() != repository.baseline
    assert observed[-1].status == "remote_confirmed"
    for path in (*paths.values(), *metadata):
        assert _git(repository.remote, "show", f"main:{path}").stdout.encode() == path.read_bytes()
    ledger = json.loads(STORY_LEDGER_PATH.read_bytes())
    assert (
        ledger["records"][0]["verified_delta"]["reader_text"]
        in bundle.documents[0].rendered_markdown
    )
    from_remote = load_event_v3_baseline(
        target_date=TARGET, observed_at=NOW, baseline_sha=repository.remote_head()
    )
    assert (
        from_remote.stories.records[0]
        == bundle.documents[0].story_publication_deltas[0].next_record
    )


@pytest.mark.parametrize("phase", ["pre_commit", "post_commit"])
async def test_native_failure_preserves_commit_boundary(repository: Repository, phase: str):
    _, bundle, request, metadata = prepared(repository)
    snapshots = {p: p.read_bytes() if p.exists() else None for p in metadata}
    with pytest.raises(PublicationReceiptError) as caught:
        await pipeline._stage_publish_segments(
            {d.segment: d.payload for d in bundle.documents},
            TARGET,
            phase_one_complete=True,
            finalized_bundle=bundle,
            publication_request=request,
            transactional_metadata=metadata,
            git_runner=FailingRunner(repository, phase, block=False),
        )
    assert caught.value.phase == phase
    assert repository.remote_head() == repository.baseline
    # Unconfirmed local files never become the next run's baseline.
    baseline = load_event_v3_baseline(
        target_date=TARGET, observed_at=NOW, baseline_sha=repository.baseline
    )
    assert baseline.stories.records == ()
    assert baseline.identity["us-equity"].segment_receipts == ()
    if phase == "pre_commit":
        assert repository.head() == repository.baseline
        assert (repository.work / ".git/index").read_bytes() == repository.original_index
        for path, content in snapshots.items():
            assert (path.read_bytes() if path.exists() else None) == content
    else:
        assert repository.head() != repository.baseline
        assert STORY_LEDGER_PATH.exists()
        assert caught.value.receipt.status == "outcome_unknown"


def test_native_fixed_baseline_ignores_dirty_local_ledger(repository: Repository):
    baseline, _, _, _ = prepared(repository)
    STORY_LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    STORY_LEDGER_PATH.write_text("private uncommitted invalid text")
    second = load_event_v3_baseline(
        target_date=TARGET, observed_at=NOW, baseline_sha=repository.baseline
    )
    assert second == baseline
    assert second.stories.available and second.stories.records == ()


@pytest.mark.parametrize("missing_us", [False, True])
async def test_article_trial_publishes_native_editions_with_legacy_crypto(
    repository: Repository, monkeypatch: pytest.MonkeyPatch, missing_us: bool
):
    config = EventExecutionConfig.from_env(
        {"INVESTO_EVENT_BRIEFING_MODE": "active", "INVESTO_EVENT_ARTICLE_TRIAL": "1"}
    )
    config.validate_publication()
    cases = []
    for segment in config.v3_segments[: 1 if missing_us else 2]:
        item, sample, composition, review = article_case(segment)
        outputs = iter(responses(composition, review, sample.editorial_plan.events[0].source_event))

        def runner(args, *, output_iter=outputs, **kwargs):
            return subprocess.CompletedProcess(args, 0, next(output_iter), "")

        generated = await generate_briefing_from_input(
            GenerationInput(
                target_date=TARGET,
                items=(item,),
                segment=segment,
                event_generation_policy=config.for_segment(segment),
                event_observed_at=NOW,
                runner=runner,
                watchlist_config=WatchlistConfig(),
            )
        )
        assert isinstance(generated.document, EventEditionDraft)
        cases.append((item, attach_story_follow_ups(generated.document, (), observed_at=NOW)))

    legacy = build_data_limited_briefing(TARGET, CRYPTO)
    context = native_context(*cases)
    context = replace(
        context,
        expected_segments=(*config.v3_segments, CRYPTO),
        active_segments=None,
        input_absences={"us-equity": "generation_failed"} if missing_us else {},
        anchors_by_segment={**context.anchors_by_segment, CRYPTO: ()},
        items_by_segment={**context.items_by_segment, CRYPTO: ()},
        coverage_by_segment={
            **context.coverage_by_segment,
            CRYPTO: build_segment_coverage(CRYPTO, ()),
        },
    )
    drafts = {draft.segment: draft for _, draft in cases} | {CRYPTO: legacy}
    baseline = load_event_v3_baseline(
        target_date=TARGET, observed_at=NOW, baseline_sha=repository.baseline
    )
    monkeypatch.setenv("INVESTO_DRY_RUN", "0")
    result = await pipeline.PublishStage().execute(
        pipeline.PipelineContext(
            target_date=TARGET,
            site_url_base=HttpUrl("https://example.invalid"),
            event_config=config,
        ),
        {
            "segmented_mode": True,
            "items": [item for item, _ in cases],
            "source_outcomes": (),
            "segment_briefings": drafts,
            "briefing": legacy,
            "macro_lineage_by_segment": {},
            "public_document_context": context,
            "visual_asset_paths": (),
            "event_v3_baseline": baseline,
        },
    )
    assert result.data is not None and result.data["publication_committed"] is True
    assert repository.head() == repository.remote_head() != repository.baseline
    documents = {doc.segment: doc for doc in result.data["finalized_bundle"].documents}
    assert set(documents) == set(drafts)
    assert documents[CRYPTO].edition_view is None
    assert not isinstance(documents[CRYPTO].notification_summary, EventNotificationSummaryV3)
    for _, draft in cases:
        terminal = documents[draft.segment]
        assert isinstance(terminal.notification_summary, EventNotificationSummaryV3)
        assert terminal.edition_view.edition.content_contract_version == 2
        assert read_published_event_edition(draft.segment, TARGET).status == "available"
    assert not any(
        "/crypto/" in path
        for path in _git(
            repository.remote,
            "ls-tree",
            "-r",
            "--name-only",
            "main",
            "archive/_meta/event_editions_v3",
        ).stdout.splitlines()
    )


def test_sealed_recovery_publishes_at_transaction_clock_without_changing_source_time(repository):
    baseline = load_event_v3_baseline(
        target_date=TARGET, observed_at=NOW, baseline_sha=repository.baseline
    )
    item, draft = native_case()
    bundle = finalize_public_bundle({draft.segment: draft}, context=native_context((item, draft)))
    sealed = combine_sealed_market_bundles((bundle,), target_date=TARGET, expected=(draft.segment,))
    later = NOW + timedelta(minutes=10)
    _, metadata = prepare_event_v3_publication(
        baseline, sealed, run_id="replay", observed_at=later, capture_clocks={draft.segment: NOW}
    )
    identity_path = next(path for path in metadata if path.parent.name == "event_identity_v3")
    row = json.loads(metadata[identity_path])["records"][0]
    assert row["first_published_at"] == later.isoformat().replace("+00:00", "Z")
    assert sealed.documents[0].canonical_event_receipts[0].first_published_at == NOW
    assert sealed.documents[0].rendered_markdown == bundle.documents[0].rendered_markdown
    with pytest.raises(ValueError, match="capture clocks"):
        prepare_event_v3_publication(
            baseline,
            sealed,
            run_id="replay",
            observed_at=later,
            capture_clocks={draft.segment: NOW - timedelta(seconds=1)},
        )
    with pytest.raises(ValueError):
        combine_sealed_market_bundles(
            (bundle, bundle), target_date=TARGET, expected=(draft.segment,)
        )
