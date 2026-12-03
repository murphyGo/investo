"""Complete two native equities against an existing legacy crypto publication."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import HttpUrl

from investo._internal.archive_layout import ArchiveLayout
from investo._internal.data_limited_segment import build_data_limited_briefing
from investo.briefing.quality_history import append_quality_snapshot, resolve_quality_history_path
from investo.models.event_config import EventExecutionConfig
from investo.models.segments import CRYPTO
from investo.orchestrator import pipeline
from investo.orchestrator.equity_recovery import EQUITIES, EquityEditionRecovery
from investo.orchestrator.event_publication import load_event_v3_baseline
from investo.orchestrator.event_receipts import EVENT_RECEIPT_PATH
from investo.orchestrator.pipeline import _build_quality_snapshot as build_snapshot
from investo.publisher.watchlist_pages import write_daily_impact_page as write_impact
from tests._helpers.event_context_v3 import NOW
from tests._helpers.event_document_v3 import TARGET, native_case, native_context
from tests.integration.test_event_publication_boundary import Repository, _checked
from tests.integration.test_event_publication_boundary import repository as repository


@pytest.fixture(autouse=True)
def local_publication_paths(monkeypatch):
    monkeypatch.setenv("INVESTO_QUALITY_HISTORY_PATH", "archive/_meta/quality_history.jsonl")
    monkeypatch.setattr(
        "investo.publisher.watchlist_pages.WATCHLIST_PAGES_ROOT", Path("site_docs/watchlist")
    )


def original(
    repository: Repository, *, crypto_bytes: bytes | None = None
) -> tuple[str, dict[Path, bytes]]:
    layout = ArchiveLayout()
    archived = layout.briefing_path(TARGET, CRYPTO)
    asset = layout.asset_dir(TARGET, CRYPTO) / "chart.svg"
    sentinel_files = {
        archived: (
            build_data_limited_briefing(TARGET, CRYPTO).rendered_markdown.encode()
            if crypto_bytes is None
            else crypto_bytes
        ),
        asset: b"<svg/>",
        Path(f"archive/_meta/run_traces/{TARGET}/crypto.json"): b'{"watched_events":[]}',
        Path("archive/_meta/forecast_log.jsonl"): b'{"segment":"crypto","value":1}\n',
        Path("archive/_meta/coverage.jsonl"): b'{"sources":{}}\n',
        EVENT_RECEIPT_PATH: EVENT_RECEIPT_PATH.read_bytes(),
    }
    for path, content in sentinel_files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    quality = {
        "date": str(TARGET),
        "published_segments": 1,
        "current_run_briefings_observed": 1,
        "watchpoint_synthesized": 7,
        "current_run_data_limited_briefings": 1,
        "current_run_core_missing_segments": 0,
        "current_run_segments_limited_or_worse": 1,
        "current_run_degraded_segments": 0,
        "current_run_numeric_containment_actions": 0,
        "total_failed_sources": 5,
        "current_run_configured_sources": 50,
        "current_run_attempted_sources": 45,
        "current_run_skipped_sources": 5,
        "current_run_zero_item_sources": 9,
        "worst_severity": "limited",
        "figures_presence": 0.0,
        "figures_verified": None,
    }
    resolve_quality_history_path().write_text(json.dumps(quality) + "\n")
    daily = Path("site_docs/watchlist/daily.md")
    daily.parent.mkdir(parents=True, exist_ok=True)
    daily.write_text(
        f"# 오늘의 관심 자산 영향 — {TARGET}\n\nBTC evidence from original run\n\n"
        "## 관련 시황\n\n- [크립토](../archive/crypto.md)\n\nprior diagnostics\n"
    )
    _checked(repository.work, "add", ".")
    _checked(repository.work, "commit", "-m", "original crypto publication")
    _checked(repository.work, "push", "origin", "main")
    return repository.head(), sentinel_files


def test_archived_view_round_trips_the_exact_original_blob(repository):
    markdown = build_data_limited_briefing(TARGET, CRYPTO).rendered_markdown
    # The byte stream includes decomposed Hangul, CRLF and trailing whitespace.
    # Parsing sections for validation must preserve all three in the public projection.
    original_bytes = (
        ("# \u1100\u1161\n" + markdown + "\n  \n").replace("\n", "\r\n").encode("utf-8")
    )
    sha, _ = original(repository, crypto_bytes=original_bytes)
    view = EquityEditionRecovery.load(sha, TARGET).crypto
    path = ArchiveLayout().briefing_path(TARGET, CRYPTO)
    assert view.rendered_markdown.encode("utf-8") == original_bytes == path.read_bytes()
    assert repository.head() == sha
    path.write_bytes(b"subsequent working-tree edit")
    assert view.rendered_markdown.encode("utf-8") == original_bytes


def test_original_receipt_accepts_independent_updates_and_detects_protected_changes(repository):
    sha, protected = original(repository)
    Path("unrelated-insights").write_text("updated")
    _checked(repository.work, "add", "unrelated-insights")
    _checked(repository.work, "commit", "-m", "independent dashboard")
    assert EquityEditionRecovery.load(sha, TARGET).crypto.target_date == TARGET
    with pytest.raises(ValueError, match="originally publish"):
        EquityEditionRecovery.load(repository.head(), TARGET)
    with pytest.raises(ValueError, match="originally publish"):
        EquityEditionRecovery.load(sha, date(2025, 1, 2))
    next(iter(protected)).write_bytes(b"overwritten")
    with pytest.raises(ValueError, match="local changes"):
        EquityEditionRecovery.load(sha, TARGET)


@pytest.mark.parametrize("markets", [EQUITIES, EQUITIES[:1]], ids=["both-ready", "one-failed"])
async def test_recovery_publishes_two_equities_or_nothing(repository, monkeypatch, markets):
    sha, protected = original(repository)
    recovery = EquityEditionRecovery.load(sha, TARGET)
    cases = [native_case(market) for market in markets]
    baseline = load_event_v3_baseline(target_date=TARGET, observed_at=NOW, baseline_sha=sha)
    original_index = pipeline.update_latest_index_pages
    observed = {}

    def record_index(*args, **kwargs):
        observed["index"] = tuple(kwargs["segment_briefings"])
        assert kwargs["preserve_segment_indices"] == (CRYPTO,)
        return original_index(*args, **kwargs)

    def record_og(day, docs):
        observed["og"] = tuple(docs)
        return Path("site_docs/unchanged.md")

    monkeypatch.setattr(pipeline, "update_latest_index_pages", record_index)
    monkeypatch.setattr(pipeline, "write_og_card", record_og)
    monkeypatch.setattr(pipeline, "_build_quality_snapshot", build_snapshot)
    monkeypatch.setattr(pipeline, "append_quality_snapshot", append_quality_snapshot)
    monkeypatch.setattr("investo.publisher.watchlist_pages.write_daily_impact_page", write_impact)
    config = EventExecutionConfig.from_env(
        {
            "INVESTO_EVENT_BRIEFING_MODE": "active",
            "INVESTO_EVENT_ARTICLE_TRIAL": "1",
            "INVESTO_EVENT_GENERATION_PROFILE": "chief_editor",
        }
    )
    result = await pipeline.PublishStage().execute(
        pipeline.PipelineContext(
            target_date=TARGET,
            site_url_base=HttpUrl("https://example.invalid"),
            event_config=config,
            equity_recovery=recovery,
        ),
        {
            "segmented_mode": True,
            "items": [item for item, _ in cases],
            "source_outcomes": (),
            "segment_briefings": {draft.segment: draft for _, draft in cases},
            "briefing": cases[0][1],
            "macro_lineage_by_segment": {},
            "public_document_context": native_context(*cases),
            "visual_asset_paths": (),
            "event_v3_baseline": baseline,
        },
    )
    for path, expected in protected.items():
        assert path.read_bytes() == expected
        assert _checked(repository.remote, "rev-parse", f"main:{path}") == _checked(
            repository.work, "rev-parse", f"{sha}:{path}"
        )
    if markets != EQUITIES:
        assert result.status == "failed"
        assert repository.remote_head() == sha and not observed
        return
    assert result.status == "ok", result.error
    assert repository.remote_head() == repository.head() != sha
    assert result.data["publication_receipts"][-1].status == "remote_confirmed"
    assert observed == {"index": (*EQUITIES, CRYPTO), "og": (*EQUITIES, CRYPTO)}
    quality = json.loads(resolve_quality_history_path().read_text())
    assert quality["published_segments"] == quality["current_run_briefings_observed"] == 3
    assert quality["total_failed_sources"] == 5 and quality["current_run_zero_item_sources"] == 9
    assert quality["original_crypto_quality"] == recovery.quality_row
    assert quality["watchpoint_synthesized"] >= 7 and quality["worst_severity"] in {
        "limited",
        "failed",
    }
    daily = Path("site_docs/watchlist/daily.md").read_text()
    assert all(f"archive/{s}/" in daily for s in (*EQUITIES, CRYPTO))
    assert "BTC evidence from original run" in daily and "prior diagnostics" in daily
    with pytest.raises(ValueError, match="changed since"):
        EquityEditionRecovery.load(sha, TARGET)
