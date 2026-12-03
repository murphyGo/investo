"""Complete a crypto-only edition using two independently verified model recordings."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from investo.__main__ import _write_github_outputs
from investo._internal.source_specs import source_skip_reasons
from investo.models import NormalizedItem, PipelineResult, PipelineStatus, SourceOutcome
from investo.models.publication import PublishReceipt
from investo.models.segments import CRYPTO
from investo.orchestrator.codex_runtime import validate_private_context
from investo.orchestrator.date_resolution import resolve_target_date
from investo.orchestrator.equity_recovery import EQUITIES, EquityEditionRecovery
from investo.orchestrator.event_publication import (
    load_event_v3_baseline,
    prepare_event_v3_publication,
)
from investo.orchestrator.pipeline import _stage_publish_segments
from investo.publisher.public_document import combine_sealed_market_bundles

if TYPE_CHECKING or __package__:
    from scripts.sealed_equity_replay import replay_sealed_equity
else:
    # In isolated mode only the immutable, reviewed checkout supplies sibling scripts.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from sealed_equity_replay import replay_sealed_equity


async def publish_replayed_equities(root: Path, target: date, baseline_sha: str) -> PipelineResult:
    started = time.monotonic()
    checkout = Path.cwd()
    recovery = EquityEditionRecovery.load(baseline_sha, target)
    bundles = []
    capture_clocks = {}
    items: dict[str, NormalizedItem] = {}
    reports = []
    for market in EQUITIES:
        inputs, replay = await replay_sealed_equity(
            root,
            segment=market,
            target_date=target,
            baseline_sha=baseline_sha,
            history_checkout=checkout,
        )
        if inputs.event_observed_at is None:
            raise ValueError("capture timestamp missing")
        capture_clocks[market] = inputs.event_observed_at
        bundles.append(replay.finalized)
        if (
            replay.finalized.promotion_manifest
            or replay.finalized.documents[0].news_window_consumptions
        ):
            raise ValueError("unexpected external assets or news cursor in sealed recovery")
        for item in inputs.items:
            items[item.model_dump_json()] = item
        report = json.loads((root / market / "source-evidence.json").read_bytes())[
            "source_outcomes"
        ]
        manifest = json.loads((root / market / "manifest.json").read_bytes())
        if sum(row["item_count"] for row in report) != manifest["collected_item_count"]:
            raise ValueError("captured collection total does not match source outcomes")
        reports.append((inputs.event_observed_at, report))
    # Each market was captured independently. Global counters describe one
    # complete observation; never sum or splice overlapping collection runs.
    _, latest_report = max(reports, key=lambda observed: observed[0])
    skip_reasons = source_skip_reasons(
        enable=os.getenv("INVESTO_SOURCE_ENABLE", ""),
        disable=os.getenv("INVESTO_SOURCE_DISABLE", ""),
    )
    source_outcomes = []
    for row in latest_report:
        if row["status"] == "skipped":
            row = {**row, "skip_reason": skip_reasons[row["source_name"]]}
        elif row["status"] == "failed":
            row = {**row, "failure_reason": "녹화에서 사유 생략"}
        source_outcomes.append(SourceOutcome(**row))
    recovery = replace(
        recovery, captured_collection_total=sum(o.item_count for o in source_outcomes)
    )
    bundle = combine_sealed_market_bundles(bundles, target_date=target, expected=EQUITIES)
    now = datetime.now(UTC)
    baseline = load_event_v3_baseline(
        target_date=target, observed_at=now, baseline_sha=baseline_sha
    )
    request, metadata = prepare_event_v3_publication(
        baseline,
        bundle,
        run_id="event-v3-" + uuid4().hex,
        observed_at=now,
        preserve_segments=(CRYPTO,),
        capture_clocks=capture_clocks,
    )
    # Each capture was observed independently of the live cursor collection. The
    # normal v3 transaction records only what was actually sealed and published.
    receipts: list[PublishReceipt] = []
    paths = await _stage_publish_segments(
        {doc.segment: doc.payload for doc in bundle.documents},
        target,
        items=tuple(items.values()),
        source_outcomes=source_outcomes,
        phase_one_complete=True,
        finalized_bundle=bundle,
        publication_request=request,
        transactional_metadata=metadata,
        publication_receipts=receipts,
        equity_recovery=recovery,
    )
    if tuple(paths) != EQUITIES or not receipts or receipts[-1].status != "remote_confirmed":
        raise ValueError("remote publication was not confirmed")
    return PipelineResult(
        target_date=target,
        status=PipelineStatus.SUCCESS,
        publication_committed=True,
        stages={"generate": "verified_replay", "publish": "ok", "notify_briefing": "skipped"},
        duration_seconds=time.monotonic() - started,
        source_outcomes=tuple(source_outcomes),
        segment_outcomes=bundle.segment_outcomes,
        publication_receipts=tuple(receipts),
    )


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    target = resolve_target_date(datetime.now(UTC))
    try:
        validate_private_context(dict(os.environ))
        if (
            os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.environ.get("INVESTO_TARGET_DATE") != target.isoformat()
            or os.environ.get("INVESTO_CONFIRMED_EDITION_DATE") != target.isoformat()
            or os.environ.get("INVESTO_EVENT_GENERATION_PROFILE") != "chief_editor"
            or os.environ.get("INVESTO_EVENT_BRIEFING_MODE") != "active"
            or os.environ.get("INVESTO_DRY_RUN") != "0"
        ):
            raise ValueError("unexpected publication context")
        result = asyncio.run(
            publish_replayed_equities(
                Path(os.environ["INVESTO_SEALED_EQUITY_RECOVERY_DIR"]),
                target,
                os.environ["INVESTO_RECOVER_EQUITIES_FROM"],
            )
        )
    except Exception as exc:
        # Model recordings and original provider text are private.
        logging.error("sealed recovery failed type=%s", type(exc).__name__)
        result = PipelineResult(
            target_date=target,
            status=PipelineStatus.FAILED,
            content_completeness="none",
            duration_seconds=0,
        )
    _write_github_outputs(result)
    logging.info("[pipeline] complete target_date=%s status=%s", target, result.status)
    return 0 if result.publication_committed else 1


if __name__ == "__main__":
    raise SystemExit(main())
