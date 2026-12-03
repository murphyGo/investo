"""Read-only original evidence for completing a crypto-only live edition."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

from investo._internal.archive_layout import ArchiveLayout
from investo.briefing._assembly.text_normalize import parse_six_sections
from investo.briefing.quality_history import DEFAULT_QUALITY_HISTORY_PATH, QualitySnapshot
from investo.models.segments import CRYPTO, DOMESTIC_EQUITY, US_EQUITY

EQUITIES = (DOMESTIC_EQUITY, US_EQUITY)


def recovery_guard_paths(target: date) -> tuple[Path, ...]:
    layout = ArchiveLayout()
    return (
        *(layout.briefing_path(target, s) for s in (*EQUITIES, CRYPTO)),
        *(layout.asset_dir(target, s) for s in (*EQUITIES, CRYPTO)),
        Path("archive/_meta"),
        Path("site_docs/watchlist"),
        Path("site_docs/index.md"),
        Path("site_docs/quality.md"),
        Path("archive/index.md"),
        *(Path("archive") / s / "index.md" for s in (*EQUITIES, CRYPTO)),
        *(
            Path("site_docs/assets") / f"og-card.{suffix}"
            for suffix in ("svg", "svg.json", "png", "png.json")
        ),
    )


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True, timeout=15).strip()


def validate_recovery_tree(sha: str, target: date) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("invalid original publication SHA")
    layout = ArchiveLayout()
    original = str(layout.briefing_path(target, CRYPTO))
    if (
        _git(
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "--diff-filter=A",
            "-r",
            sha,
            "--",
            original,
        )
        != original
    ):
        raise ValueError("commit did not originally publish the confirmed crypto edition")
    _git("merge-base", "--is-ancestor", sha, "HEAD")
    paths = tuple(str(p) for p in recovery_guard_paths(target))
    if _git("diff", "--name-only", sha, "HEAD", "--", *paths):
        raise ValueError("partial edition publication inputs changed since original commit")
    if _git("status", "--porcelain", "--", *paths):
        raise ValueError("partial edition publication inputs contain local changes")
    for segment in EQUITIES:
        if (
            layout.briefing_path(target, segment).exists()
            or layout.asset_dir(target, segment).exists()
        ):
            raise ValueError("equity edition already exists")


@dataclass(frozen=True, slots=True)
class ArchivedCryptoEdition:
    """Original Git blob for read-only projections of the already published market."""

    target_date: date
    original_bytes: bytes

    def __post_init__(self) -> None:
        body, marker, disclaimer = self.rendered_markdown.partition("## ⑦ 면책조항")
        if not marker or not disclaimer.strip():
            raise ValueError("archived crypto disclaimer missing")
        parse_six_sections(body)

    @property
    def rendered_markdown(self) -> str:
        return self.original_bytes.decode("utf-8")


@dataclass(frozen=True)
class EquityEditionRecovery:
    crypto: ArchivedCryptoEdition
    quality_row: dict[str, Any]
    captured_collection_total: int | None = None

    @classmethod
    def load(cls, sha: str, target: date) -> EquityEditionRecovery:
        validate_recovery_tree(sha, target)
        crypto_path = ArchiveLayout().briefing_path(target, CRYPTO)
        original_bytes = subprocess.check_output(
            ["git", "cat-file", "blob", f"{sha}:{crypto_path}"], timeout=15
        )
        crypto = ArchivedCryptoEdition(target, original_bytes)
        rows = [
            r
            for line in _git("show", f"{sha}:{DEFAULT_QUALITY_HISTORY_PATH}").splitlines()
            if (r := json.loads(line)).get("date") == target.isoformat()
        ]
        if len(rows) != 1 or (
            rows[0].get("published_segments"),
            rows[0].get("current_run_briefings_observed"),
        ) != (1, 1):
            raise ValueError("original crypto-only quality receipt unavailable")
        original = rows[0]
        required_counts = (
            "current_run_data_limited_briefings",
            "current_run_core_missing_segments",
            "current_run_segments_limited_or_worse",
            "watchpoint_synthesized",
            "current_run_degraded_segments",
            "current_run_numeric_containment_actions",
        )
        if any(
            type(original.get(field)) is not int or original[field] < 0 for field in required_counts
        ):
            raise ValueError("original crypto quality evidence has unsupported counters")
        return cls(crypto, original)

    def combined_quality(self, new: QualitySnapshot) -> QualitySnapshot:
        """Keep the original measurements for crypto; the two equity observations are fresh."""
        if new.published_segments != 2 or new.current_run_briefings_observed != 2:
            raise ValueError("two finalized equities required for recovery")
        # Routed snapshots contain a subset of the global collection. Its recorded
        # source outcomes retain the original total across all three markets.
        if self.captured_collection_total is not None:
            new = replace(new, total_items=self.captured_collection_total)
        old = self.quality_row
        old_limited = int(old["current_run_data_limited_briefings"])
        equity_count = 2 - new.current_run_data_limited_briefings
        crypto_count = 1 - old_limited
        denominator = equity_count + crypto_count

        def rate(key: str, value: float | None) -> float | None:
            if (
                not denominator
                or (equity_count and value is None)
                or (crypto_count and old.get(key) is None)
            ):
                return None
            return ((value or 0) * equity_count + (old.get(key) or 0) * crypto_count) / denominator

        # The original global collection is shared across markets. Use a real
        # observation for all its counters rather than summing overlapping sources.
        older_is_worse = (
            old.get("total_failed_sources", 0),
            old.get("current_run_zero_item_sources", 0),
            old.get("current_run_skipped_sources", 0),
        ) >= (
            new.total_failed_sources,
            new.current_run_zero_item_sources,
            new.current_run_skipped_sources,
        )
        collection = (
            replace(
                new,
                **{
                    field: old[field]
                    for field in (
                        "total_items",
                        "total_failed_sources",
                        "current_run_configured_sources",
                        "current_run_attempted_sources",
                        "current_run_skipped_sources",
                        "current_run_zero_item_sources",
                    )
                    if field in old
                },
            )
            if older_is_worse
            else new
        )
        return replace(
            collection,
            original_crypto_quality=old,
            source_liveness=(
                min(new.source_liveness, old["source_liveness"])
                if new.source_liveness is not None and old.get("source_liveness") is not None
                else None
            ),
            published_segments=3,
            current_run_briefings_observed=3,
            current_run_data_limited_briefings=new.current_run_data_limited_briefings + old_limited,
            fallback_ratio=(new.current_run_data_limited_briefings + old_limited) / 3,
            figures_presence=rate("figures_presence", new.figures_presence) or 0,
            figures_verified=rate("figures_verified", new.figures_verified),
            current_run_core_missing_segments=new.current_run_core_missing_segments
            + old["current_run_core_missing_segments"],
            current_run_segments_limited_or_worse=new.current_run_segments_limited_or_worse
            + old["current_run_segments_limited_or_worse"],
            watchpoint_synthesized=new.watchpoint_synthesized + old["watchpoint_synthesized"],
            current_run_degraded_segments=new.current_run_degraded_segments
            + old["current_run_degraded_segments"],
            current_run_numeric_containment_actions=new.current_run_numeric_containment_actions
            + old["current_run_numeric_containment_actions"],
        )
