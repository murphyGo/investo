"""Reproduce an authenticated, privately staged equity rehearsal through E1-E6."""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from investo.briefing.generation_contract import GenerationInput, NativeEventGenerationResult
from investo.briefing.watchlist import DEFAULT_WATCHLIST_PATH, load_watchlist
from investo.models.event_document import EventEditionDraft
from investo.models.segments import MarketSegment
from investo.orchestrator.event_preview import EventPreviewResult, preview_event_briefing

if TYPE_CHECKING or __package__:
    from scripts.compare_briefing_editors import FrozenInput
else:
    from compare_briefing_editors import FrozenInput


class SealedReplayError(ValueError):
    """Safe for operator logs. Never include artifact contents or filesystem paths."""


def _read(folder: Path, name: str, limit: int) -> bytes:
    path = folder / name
    if path.is_symlink() or not path.is_file():
        raise SealedReplayError("sealed_replay.file_invalid")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise SealedReplayError("sealed_replay.file_invalid")
    return data


class _RecordedCalls:
    def __init__(self, recording: bytes, count: int) -> None:
        decoded = json.loads(recording)
        self.rows = decoded["records"]
        if (
            decoded["schema_version"] != 1
            or decoded["status"] != "complete"
            or decoded["basis"] != "private_model_io"
            or type(count) is not int
            or not 1 <= count <= 5
            or not (
                count == decoded["calls_started"] == decoded["calls_completed"] == len(self.rows)
            )
        ):
            raise SealedReplayError("sealed_replay.call_manifest_invalid")
        for i, record in enumerate(self.rows, 1):
            if (
                record["call"] != i
                or record["returncode"] != 0
                or any(
                    hashlib.sha256(record[k].encode()).hexdigest() != record[k + "_sha256"]
                    for k in ("prompt", "stdout")
                )
            ):
                raise SealedReplayError("sealed_replay.record_invalid")
        self.consumed = 0

    def __call__(
        self,
        args: list[str],
        *,
        capture_output: bool,
        text: bool,
        timeout: float,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if self.consumed >= len(self.rows) or self.rows[self.consumed]["prompt"] != input:
            raise SealedReplayError("sealed_replay.prompt_mismatch")
        record = self.rows[self.consumed]
        self.consumed += 1
        return subprocess.CompletedProcess(args, 0, record["stdout"], "")


async def replay_sealed_equity(
    root: Path,
    *,
    segment: MarketSegment,
    target_date: date,
    baseline_sha: str,
    history_checkout: Path,
) -> tuple[GenerationInput, EventPreviewResult]:
    """Caller authenticates the six immutable files before staging them in its private dir."""
    try:
        if segment not in ("domestic-equity", "us-equity"):
            raise SealedReplayError("sealed_replay.segment_invalid")
        folder = root / segment
        if not folder.is_dir() or folder.is_symlink() or root.is_symlink():
            raise SealedReplayError("sealed_replay.file_invalid")
        manifest = json.loads(_read(folder, "manifest.json", 16 * 1024))
        if any(
            manifest.get(k) != v
            for k, v in {
                "schema_version": 1,
                "mode": "preview",
                "status": "sealed",
                "provider": "codex",
                "article_profile": "chief_editor",
                "document_schema": 3,
                "finalized_document_count": 1,
                "target_date": target_date.isoformat(),
                "segment": segment,
                "event_baseline_sha": baseline_sha,
                "event_baseline_available": True,
            }.items()
        ):
            raise SealedReplayError("sealed_replay.manifest_mismatch")
        snapshot = folder / "source-evidence.json"
        if snapshot.is_symlink() or not snapshot.is_file():
            raise SealedReplayError("sealed_replay.file_invalid")
        frozen = FrozenInput.read(snapshot, history_checkout=history_checkout)
        saved = EventEditionDraft.model_validate_json(_read(folder, "edition.json", 128 * 1024))
        agenda = json.loads(_read(folder, "editor-agenda.json", 128 * 1024))
        markdown = _read(folder, "preview.md", 256 * 1024)
        replay = _RecordedCalls(
            _read(folder, "model-recording.json", 1024 * 1024), manifest["model_call_count"]
        )
        if (
            not frozen.contexts
            or saved.target_date != target_date
            or saved.segment != segment
            or hashlib.sha256(markdown).hexdigest() != manifest["markdown_sha256"]
            or len(markdown) != manifest["markdown_bytes"]
        ):
            raise SealedReplayError("sealed_replay.capture_mismatch")
        request = replace(
            frozen.request("chief_editor", replay, lambda *_: None),
            match_editor_candidates=False,
            observe_editorial_plan=None,
            watchlist_config=load_watchlist(history_checkout / DEFAULT_WATCHLIST_PATH),
            market_anchors=saved.market_reference.anchors,
        )
        result = await preview_event_briefing(request)
        generation = result.generation
        if (
            not isinstance(generation, NativeEventGenerationResult)
            or len(result.finalized.documents) != 1
        ):
            raise SealedReplayError("sealed_replay.generation_mismatch")
        actual = generation.document
        document = result.finalized.documents[0]
        # Local processing time differs from the original real-model run. All other
        # fields, including per-call byte counts, the entire review and terminal prose, must match.
        volatile = {"article_generation_trace": {"stage_elapsed_s"}}
        if (
            replay.consumed != len(replay.rows)
            or actual.model_dump(exclude=volatile) != saved.model_dump(exclude=volatile)
            or saved.article_generation_trace is None
            or saved.article_generation_trace.model_dump(mode="json") != manifest["article_trace"]
            or [
                hashlib.sha256(r.review.model_dump_json().encode()).hexdigest()
                for r in actual.article_readiness
            ]
            != manifest["article_review_hashes"]
            or generation.chief_agenda is None
            or generation.chief_agenda.model_dump(mode="json") != agenda
            or document.segment != segment
            or document.edition_view is None
            or document.rendered_markdown.encode() != markdown
            or document.markdown_sha256 != manifest["markdown_sha256"]
            or document.edition_view.edition.projection_sha256 != manifest["projection_sha256"]
        ):
            raise SealedReplayError("sealed_replay.result_mismatch")
        return request, result
    except SealedReplayError:
        raise
    except Exception:
        # Input validation errors may contain private source fragments.
        raise SealedReplayError("sealed_replay.invalid") from None
