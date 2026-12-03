#!/usr/bin/env python3
"""Collect and seal one private event preview using the existing Claude budget."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Mapping
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, Never, cast, get_args

import httpx

from investo.briefing._core.classification import event_classification_diagnostics
from investo.briefing.claude_code import ClaudeRunner
from investo.briefing.codex_cli import CodexRunner
from investo.briefing.context import load_recent_briefings, resolve_recent_days
from investo.briefing.errors import BriefingGenerationError
from investo.briefing.event_article_review import ArticleCompositionError
from investo.briefing.event_context import ContextEvidenceError, prepare_context_documents
from investo.briefing.event_input import select_event_input_items
from investo.briefing.event_narrative import event_synthesis_diagnostics
from investo.briefing.event_routing import share_official_event_candidates
from investo.briefing.generation_contract import GenerationInput
from investo.briefing.segments import segment_items
from investo.briefing.watchlist import DEFAULT_WATCHLIST_PATH, load_watchlist
from investo.models.enrichment import (
    DEFAULT_ENRICHMENT_POLICY,
    EnrichmentPolicy,
    EnrichmentQualification,
)
from investo.models.event_article import ARTICLE_FAILURE_CODES
from investo.models.event_config import EVENT_PROFILES, EventExecutionConfig, EventProfile
from investo.models.event_context import ContextRule
from investo.models.segments import DOMESTIC_EQUITY, MarketSegment
from investo.orchestrator._event_preview_capture import DartCapture
from investo.orchestrator.domestic_anchor_quarantine import (
    load_previous_domestic_anchor_closes,
    project_domestic_public_items,
)
from investo.orchestrator.event_evidence import (
    load_event_evidence_qualification,
    prepare_event_evidence,
)
from investo.orchestrator.event_preview import (
    event_preview_compliance_diagnostics,
    preview_event_briefing,
)
from investo.orchestrator.event_publication import EventV3Baseline, load_event_v3_baseline
from investo.orchestrator.event_receipts import (
    EventReceiptBaseline,
    load_committed_event_receipts,
)
from investo.orchestrator.pipeline import SEGMENT_GENERATION_POLICIES, _reconcile_anchor_closes
from investo.orchestrator.stage_context import (
    SEGMENT_ORDER,
    _build_kr_anchors_from_verdicts,
    _load_market_anchors_for_run,
    _snapshot_close_by_ticker,
)
from investo.publisher._public_document_policy import SURFACE_ISSUE_CODES
from investo.publisher.errors import PublisherGitError
from investo.publisher.public_document import PublicDocumentFinalizationError
from investo.sources import collect_sources
from investo.sources._dart_discovery import DartDiscoveryAdapter
from investo.sources._dart_preview_profiles import DART_PREVIEW_PROFILES
from investo.sources.event_evidence import _dart_transport_allowed, load_source_slot_qualification

_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_MAX_MARKDOWN_BYTES = 256 * 1024
_MAX_MANIFEST_BYTES = 16 * 1024
_MAX_MODEL_RECORDING_BYTES = 1024 * 1024
_MAX_MODEL_RECORDING_CALLS = 12
_MAX_SOURCE_FILE_BYTES = 256 * 1024
MAX_FROZEN_SOURCE_BYTES = 1024 * 1024
_CONTEXT_RULES = frozenset(get_args(ContextRule))
_FAILURE_STAGES = {
    "run_preview": "preview",
    "collect_sources": "collection",
    "_load_market_anchors_for_run": "anchors",
    "project_domestic_public_items": "projection",
    "share_official_event_candidates": "routing",
    "generate_briefing_from_input": "generation",
    "_classify": "classification",
    "parse_event_classification": "classification",
    "_synthesize": "synthesis",
    "parse_event_synthesis": "synthesis",
    "finalize_public_bundle": "finalization",
    "evaluate_event_quality": "event_quality",
    "_write_private": "artifact",
}
_UNEXPECTED_FAILURES = {
    AssertionError: "runtime.assertion_error",
    AttributeError: "runtime.attribute_error",
    KeyError: "runtime.key_error",
    NameError: "runtime.name_error",
    TypeError: "runtime.type_error",
    RuntimeError: "runtime.runtime_error",
    UnboundLocalError: "runtime.unbound_local_error",
}
_FINALIZATION_ISSUES = SURFACE_ISSUE_CODES | frozenset(
    {
        "bundle.zero_survivors",
        "compliance.language",
        "disclaimer.canonical",
        "disclaimer.first_viewport",
        "document.fallback_exhausted",
        "document.fallback_repeat",
        "document.fallback_unavailable",
        "document.survivor_fixed_point_exhausted",
        "entity.fact_contradiction",
        "event.reconciliation_unstable",
        "event.watchpoint_mismatch",
        "event.narrative_invalid",
        "event.selection_mismatch",
        "event.fact_unsupported",
        "event.entity_unsupported",
        "event.evidence_invalid",
        "generation.failed",
        "input.briefing_keys",
        "input.target_date",
        "invariant.bundle_factory",
        "invariant.draft_factory",
        "invariant.notification_summary",
        "invariant.phase_handler",
        "invariant.phase_handler_exception",
        "invariant.phase_transition",
        "news.window_projection_mismatch",
        "numeric.anchor_assertion",
        "numeric.fallback_exhausted",
        "summary.event_mismatch",
        "summary.first_viewport",
        "summary.invalid_conclusion",
        "summary.invalid_coverage_label",
        "summary.invalid_watchlist",
        "summary.missing_conclusion",
    }
)


class PreviewInputError(ValueError):
    """A fixed CLI error; never echo caller paths or private data."""


class _ModelRecording:
    """Opt-in encrypted-artifact input; never includes argv, stderr or auth state."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.started = 0
        self.completed = 0
        self._rows: list[dict[str, object]] = []
        self._bytes = 0
        self._failure: str | None = None

    def begin(self) -> int:
        with self._lock:
            self.started += 1
            return self.started

    def finish(self, number: int, prompt: str, result: subprocess.CompletedProcess[str]) -> None:
        with self._lock:
            self.completed += 1
            if self._failure is not None:
                return
            try:
                if (
                    number > _MAX_MODEL_RECORDING_CALLS
                    or not isinstance(prompt, str)
                    or not isinstance(result.stdout, str)
                    or type(result.returncode) is not int
                    or not -255 <= result.returncode <= 255
                    or len(prompt) + len(result.stdout) > _MAX_MODEL_RECORDING_BYTES
                ):
                    raise ValueError
                prompt_bytes, stdout_bytes = prompt.encode(), result.stdout.encode()
                row: dict[str, object] = {
                    "call": number,
                    "prompt": prompt,
                    "stdout": result.stdout,
                    "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
                    "stdout_sha256": hashlib.sha256(stdout_bytes).hexdigest(),
                    "returncode": result.returncode,
                }
                size = len(json.dumps(row, ensure_ascii=False).encode())
                if self._bytes + size > _MAX_MODEL_RECORDING_BYTES - 4096:
                    raise ValueError
                self._rows.append(row)
                self._bytes += size
            except (TypeError, ValueError):
                self._failure = "budget_or_encoding_unavailable"
                self._rows.clear()
                self._bytes = 0

    def abort(self) -> None:
        with self._lock:
            self.completed += 1
            self._failure = "incomplete"
            self._rows.clear()
            self._bytes = 0

    def encode(self) -> bytes:
        with self._lock:
            status = self._failure or (
                "complete" if self.started == self.completed else "incomplete"
            )
            encoded = json.dumps(
                {
                    "schema_version": 1,
                    "basis": "private_model_io",
                    "status": status,
                    "calls_started": self.started,
                    "calls_completed": self.completed,
                    "records": self._rows,
                },
                ensure_ascii=False,
            ).encode()
            if len(encoded) > _MAX_MODEL_RECORDING_BYTES:
                raise PreviewInputError
            return encoded


class _RecordingCodexRunner(CodexRunner):
    """Delegate to the same managed runner, preserving its type for retry accounting."""

    def __init__(self, delegate: CodexRunner, recording: _ModelRecording) -> None:
        self._delegate = delegate
        self._recording = recording

    def close(self) -> None:
        self._delegate.close()

    def __call__(
        self,
        args: list[str],
        *,
        capture_output: bool,
        text: bool,
        timeout: float,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        number = self._recording.begin()
        try:
            result = self._delegate(
                args, capture_output=capture_output, text=text, timeout=timeout, input=input
            )
        except BaseException:
            self._recording.abort()
            raise
        self._recording.finish(number, input or "", result)
        return result


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        del message
        raise PreviewInputError


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = _Parser(description=__doc__)
    parser.add_argument("--target-date", required=True, type=date.fromisoformat)
    parser.add_argument("--segment", required=True, choices=SEGMENT_ORDER)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--baseline-sha", help="Trusted remote data checkout commit; read only.")
    parser.add_argument("--document-schema", choices=(2, 3), type=int, default=2)
    parser.add_argument("--official-body-preview", action="store_true")
    parser.add_argument("--dart-body-preview", action="store_true")
    parser.add_argument(
        "--dart-parser-profile",
        choices=("price", "schedule", "trust-termination", "trust-termination-notes"),
        default="price",
    )
    parser.add_argument("--dart-parser-version", choices=("v1", "v2"), default="v1")
    parser.add_argument("--article-profile", choices=EVENT_PROFILES, default="role_v1")
    parser.add_argument(
        "--record-model-io",
        action="store_true",
        help="Record bounded schema-three Codex model IO in the encrypted private artifact.",
    )
    args = parser.parse_args(argv)
    if (args.record_model_io or args.article_profile != "role_v1") and args.document_schema != 3:
        raise PreviewInputError
    if args.official_body_preview and (
        args.document_schema != 3 or args.article_profile == "role_v1"
    ):
        raise PreviewInputError
    if args.dart_body_preview and not args.official_body_preview:
        raise PreviewInputError
    if args.dart_parser_version != "v1" and not args.dart_body_preview:
        raise PreviewInputError
    if args.dart_parser_profile != "price" and (
        not args.dart_body_preview or args.dart_parser_version != "v1"
    ):
        raise PreviewInputError
    return args


def _preview_baseline(
    repository_root: Path, baseline_sha: str | None, observed_at: datetime
) -> EventReceiptBaseline | None:
    """Read only the caller's fixed remote checkout, never the working ledger.

    No SHA means unavailable history. A missing ledger in a verified tree is
    the canonical loader's known-empty initial history, as in production.
    """
    if baseline_sha is None:
        return None
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", baseline_sha) is None:
        raise PreviewInputError
    deadline = time.monotonic() + 20.0

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return subprocess.run(
            args,
            cwd=repository_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=min(10.0, remaining),
        )

    try:
        head = run(["git", "rev-parse", "--verify", "HEAD^{commit}"])
        if head.returncode != 0:
            return None
        if head.stdout.strip() != baseline_sha:
            raise PreviewInputError
        return load_committed_event_receipts(baseline_sha, observed_at=observed_at, runner=run)
    except PreviewInputError:
        raise
    except (OSError, ValueError, subprocess.TimeoutExpired, PublisherGitError):
        return None


def _preview_native_baseline(
    repository_root: Path,
    baseline_sha: str | None,
    observed_at: datetime,
    target_date: date,
    *,
    local_only: bool = False,
) -> EventV3Baseline | None:
    if baseline_sha is None:
        return None
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", baseline_sha) is None:
        raise PreviewInputError

    def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        del kwargs
        return subprocess.run(
            args,
            cwd=repository_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            # A partial clone must not lazy-fetch missing blobs during an offline comparison.
            env={**os.environ, "GIT_ALLOW_PROTOCOL": "", "GIT_NO_REPLACE_OBJECTS": "1"}
            if local_only
            else None,
        )

    head = run(["git", "rev-parse", "--verify", "HEAD^{commit}"])
    if head.returncode or head.stdout.strip() != baseline_sha:
        raise PreviewInputError
    return load_event_v3_baseline(
        target_date=target_date, observed_at=observed_at, baseline_sha=baseline_sha, runner=run
    )


def _private_path(
    output_dir: Path,
    repository_root: Path,
    *,
    record_model_io: bool = False,
    chief_editor: bool = False,
    artifact_names: tuple[str, ...] | None = None,
) -> Path:
    """Require a new, untracked, ignored directory below the real repo .tmp."""
    root = repository_root.resolve(strict=True)
    output = output_dir if output_dir.is_absolute() else root / output_dir
    private_root = root / ".tmp"
    if ".." in output.parts or not output.is_relative_to(private_root) or output == private_root:
        raise PreviewInputError
    # Reject any alias into a tracked tree, including dangling symlinks.
    for part in (output, *output.parents):
        if part == root:
            break
        if part.is_symlink():
            raise PreviewInputError
    if output.exists():
        raise PreviewInputError
    names = ("preview.md", "manifest.json") + (
        ("model-recording.json", "source-evidence.json", "dart-http-recording.json", "edition.json")
        if record_model_io
        else ()
    )
    if chief_editor:
        names += ("editor-agenda.json",)
    if artifact_names is not None:
        if not artifact_names or any(
            Path(name).is_absolute() or ".." in Path(name).parts or name in ("", ".")
            for name in artifact_names
        ):
            raise PreviewInputError
        names = artifact_names
    for name in names:
        relative = (output / name).relative_to(root).as_posix()
        ignored = subprocess.run(
            ["git", "check-ignore", "--quiet", "--no-index", "--", relative],
            cwd=root,
            capture_output=True,
            timeout=10,
            check=False,
        )
        if ignored.returncode != 0:
            raise PreviewInputError
    tracked = subprocess.run(
        ["git", "--literal-pathspecs", "ls-files", "-z", "--", output.relative_to(root).as_posix()],
        cwd=root,
        capture_output=True,
        timeout=10,
        check=False,
    )
    if tracked.returncode != 0 or tracked.stdout:
        raise PreviewInputError
    return output


def _write_private(output: Path, name: str, content: bytes) -> None:
    # A new directory and exclusive/no-follow files also reject existing
    # symlinks and hard links instead of overwriting their targets.
    if any(part.is_symlink() for part in (output, *output.parents)):
        raise PreviewInputError
    dart_token = os.environ.get("OPENDART_API_KEY", "").strip()
    if dart_token and (
        dart_token.encode() in content
        or (
            name.endswith(".json")
            and dart_token in json.dumps(json.loads(content), ensure_ascii=False)
        )
    ):
        raise PreviewInputError

    with os.fdopen(
        os.open(output / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600),
        "wb",
    ) as stream:
        stream.write(content)


class SourceSnapshotTooLargeError(PreviewInputError):
    def __init__(self, size: int, limit: int) -> None:
        self.size = size
        self.limit = limit
        super().__init__("source snapshot exceeds byte limit")


def _write_source_snapshot(
    output: Path, snapshot: Mapping[str, object], *, chief_recording: bool
) -> None:
    content = json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode()
    limit = MAX_FROZEN_SOURCE_BYTES if chief_recording else _MAX_SOURCE_FILE_BYTES
    if len(content) > limit:
        raise SourceSnapshotTooLargeError(len(content), limit)
    _write_private(output, "source-evidence.json", content)


def _failure_manifest(exc: Exception) -> dict[str, object]:
    manifest: dict[str, object] = {
        "status": "failed",
        "code": "preview.execution_failed",
        "error_type": "unexpected",
    }
    if isinstance(exc, BriefingGenerationError):
        manifest["error_type"] = "briefing_generation"
        manifest["stage"] = (
            exc.stage
            if exc.stage in {"classification", "synthesis", "post_validation", "budget"}
            else None
        )
        manifest["attempt_count"] = (
            exc.attempt_count
            if type(exc.attempt_count) is int and 0 <= exc.attempt_count <= 100
            else None
        )
        diagnostics = event_classification_diagnostics(exc.cause) or event_synthesis_diagnostics(
            exc.cause
        )
        if diagnostics:
            manifest["diagnostics"] = diagnostics
        known_causes = {
            "event_classification_unavailable: response_budget": "classification.response_budget",
            "event_classification_unavailable: invalid_schema_or_item": (
                "classification.invalid_schema_or_item"
            ),
            "event_classification_unavailable: invalid_evidence": "classification.invalid_evidence",
            "event.narrative_invalid": "event.narrative_invalid",
            "event.selection_mismatch": "event.selection_mismatch",
            "event.fact_unsupported": "event.fact_unsupported",
            "event.entity_unsupported": "event.entity_unsupported",
            "event.evidence_invalid": "event.evidence_invalid",
            "event.output_invalid": "event.output_invalid",
        }
        cause = str(exc.cause) if isinstance(exc.cause, ValueError) else ""
        if cause in ARTICLE_FAILURE_CODES:
            manifest["failure_code"] = cause
            if isinstance(exc.cause, ArticleCompositionError):
                manifest["composition_rule"] = exc.cause.rule
                manifest["composition_field"] = exc.cause.field_name
        elif cause in known_causes:
            manifest["failure_code"] = known_causes[cause]
        elif re.fullmatch(
            r"Stage [12] subprocess returned rc=-?\d{1,3}, stdout_len=\d{1,8}", cause
        ):
            manifest["failure_code"] = "generation.subprocess_failed"
        elif (
            isinstance(exc.cause, ContextEvidenceError)
            and type(exc.cause.rule_code) is str
            and exc.cause.rule_code in _CONTEXT_RULES
        ):
            manifest["failure_code"] = exc.cause.rule_code
            manifest["diagnostics"] = (exc.cause.rule_code,)
    elif isinstance(exc, PublicDocumentFinalizationError):
        manifest["error_type"] = "finalization"
        manifest["failure_code"] = "finalization.rejected"
        manifest["failure_stage"] = (
            exc.phase
            if exc.phase
            in {
                "input",
                "generated",
                "assembled",
                "projected",
                "repaired",
                "validated",
                "bundle",
                "fixed_point",
            }
            else None
        )
        codes = tuple(exc.issue_codes)[:32]
        manifest["issue_codes"] = sorted({code for code in codes if code in _FINALIZATION_ISSUES})
        manifest["unclassified_issue_count"] = sum(
            code not in _FINALIZATION_ISSUES for code in codes
        )
        diagnostics = event_preview_compliance_diagnostics(exc)
        if diagnostics:
            manifest["diagnostics"] = diagnostics
        # The underlying exception is diagnostic context only. Never unwrap
        # its message, source labels, model output, or arbitrary type name.
        cause_code = _UNEXPECTED_FAILURES.get(type(exc.cause))
        if cause_code is not None:
            manifest["cause_code"] = cause_code
    elif isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        manifest["error_type"] = "timeout"
    elif isinstance(exc, OSError):
        manifest["error_type"] = "io"
    elif isinstance(exc, SourceSnapshotTooLargeError):
        manifest.update(
            error_type="validation",
            failure_code="preview.source_snapshot_too_large",
            byte_count=exc.size,
            byte_limit=exc.limit,
        )
    elif isinstance(exc, ValueError):
        manifest["error_type"] = "validation"
    else:
        # Return only fixed categories and known boundaries, never exception
        # text, arbitrary class/frame names, paths, line source or locals.
        code = _UNEXPECTED_FAILURES.get(type(exc))
        if code is not None:
            manifest["failure_code"] = code
        frame = exc.__traceback__
        for _ in range(100):
            if frame is None:
                break
            stage = _FAILURE_STAGES.get(frame.tb_frame.f_code.co_name)
            if stage is not None:
                manifest["failure_stage"] = stage
            frame = frame.tb_next
    return manifest


async def run_preview(
    *,
    target_date: date,
    segment: MarketSegment,
    output_dir: Path,
    repository_root: Path = _REPOSITORY_ROOT,
    runner: ClaudeRunner | None = None,
    observed_at: datetime | None = None,
    baseline_sha: str | None = None,
    document_schema: int = 2,
    article_profile: EventProfile = "role_v1",
    official_body_preview: bool = False,
    dart_body_preview: bool = False,
    dart_parser_profile: Literal[
        "price", "schedule", "trust-termination", "trust-termination-notes"
    ] = "price",
    dart_parser_version: Literal["v1", "v2"] = "v1",
    enrichment_policy: EnrichmentPolicy = DEFAULT_ENRICHMENT_POLICY,
    enrichment_qualification: EnrichmentQualification | None = None,
    record_model_io: bool = False,
) -> dict[str, object]:
    """No run_pipeline, publisher, notifier, receipt or cursor writer is called."""
    if (
        segment not in SEGMENT_ORDER
        or document_schema not in (2, 3)
        or article_profile not in EVENT_PROFILES
        or (article_profile != "role_v1" and document_schema != 3)
        or enrichment_policy.mode == "active"
    ):
        raise PreviewInputError
    if type(official_body_preview) is not bool or (
        official_body_preview and (article_profile == "role_v1" or document_schema != 3)
    ):
        raise PreviewInputError
    if type(dart_body_preview) is not bool or (dart_body_preview and not official_body_preview):
        raise PreviewInputError
    if dart_parser_version not in {"v1", "v2"} or (
        dart_parser_version != "v1" and not dart_body_preview
    ):
        raise PreviewInputError
    if dart_parser_profile not in {
        "price",
        "schedule",
        "trust-termination",
        "trust-termination-notes",
    } or (
        dart_parser_profile != "price" and (not dart_body_preview or dart_parser_version != "v1")
    ):
        raise PreviewInputError
    slot_qualification = None
    if official_body_preview:
        if enrichment_policy != DEFAULT_ENRICHMENT_POLICY or enrichment_qualification is not None:
            raise PreviewInputError
        enrichment_qualification = load_event_evidence_qualification(
            _REPOSITORY_ROOT / "ops/event_source_qualification.json"
        )
        if dart_body_preview:
            profile_key = (
                dart_parser_profile if dart_parser_profile != "price" else dart_parser_version
            )
            policy_name, matrix_name, expected_parser = DART_PREVIEW_PROFILES[profile_key]
            dart_qualification = load_event_evidence_qualification(
                _REPOSITORY_ROOT / "ops" / policy_name
            )
            slot_qualification = load_source_slot_qualification(
                _REPOSITORY_ROOT / "ops" / matrix_name
            )
            if (
                dart_qualification.sources
                or dart_qualification.dart is None
                or dart_qualification.dart.parser_version != expected_parser
                or not _dart_transport_allowed(dart_qualification, slot_qualification)
            ):
                raise PreviewInputError
            enrichment_qualification = enrichment_qualification.model_copy(
                update={"dart": dart_qualification.dart}
            )
        enrichment_policy = EnrichmentPolicy(
            mode="preview",
            article_passages=True,
            max_excerpt_chars=6000,
            preview_sources=("fomc-rss", "fed-speech-rss", "dart-disclosure")
            if dart_body_preview
            else ("fomc-rss", "fed-speech-rss"),
            qualification_sha256=enrichment_qualification.policy_hash,
        )
    if type(record_model_io) is not bool or (
        record_model_io and (document_schema != 3 or not isinstance(runner, CodexRunner))
    ):
        raise PreviewInputError
    clock = observed_at or datetime.now(UTC)
    if clock.utcoffset() is None:
        raise PreviewInputError
    clock = clock.astimezone(UTC)
    output = _private_path(
        output_dir,
        repository_root,
        record_model_io=record_model_io,
        chief_editor=article_profile == "chief_editor",
    )
    baseline = (
        _preview_baseline(repository_root, baseline_sha, clock) if document_schema == 2 else None
    )
    native_baseline = (
        _preview_native_baseline(repository_root, baseline_sha, clock, target_date)
        if document_schema == 3
        else None
    )
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    preparation_started = time.monotonic()
    discovery_capture = (
        DartCapture(os.environ.get("OPENDART_API_KEY", "").strip().encode())
        if record_model_io and dart_body_preview
        else None
    )
    discovery = None
    if dart_body_preview:
        assert enrichment_qualification is not None and enrichment_qualification.dart is not None
        discovery = DartDiscoveryAdapter(
            enrichment_qualification.dart.parser_version, transport=discovery_capture
        )
    try:
        if discovery is None:
            report = await collect_sources(target_date, evidence_received_at=clock)
        else:
            report = await collect_sources(
                target_date, evidence_received_at=clock, dart_discovery=discovery
            )
    finally:
        if discovery_capture is not None:
            await discovery_capture.aclose()
    if discovery_capture is not None:
        discovery_capture.validate()
    discovery_summary = (
        {
            "query_scope": discovery.query_scope,
            "parser_version": discovery.parser_version,
            "window_coverages": [
                {
                    **asdict(row),
                    "requested_start": row.requested_start.isoformat(),
                    "end_utc": row.end_utc.isoformat(),
                }
                for row in report.window_coverages
                if row.source_name == discovery.name
            ],
        }
        if discovery is not None
        else None
    )
    capture = (
        DartCapture(os.environ.get("OPENDART_API_KEY", "").strip().encode())
        if record_model_io
        else None
    )
    async with httpx.AsyncClient(
        transport=capture, follow_redirects=False, trust_env=False
    ) as client:
        prepared = await prepare_event_evidence(
            report.items,
            report.outcomes,
            policy=enrichment_policy,
            qualification=enrichment_qualification or EnrichmentQualification(),
            received_at=clock,
            slot_qualification=slot_qualification,
            client=client,
        )
    if capture is not None:
        capture.validate()
        dart_recording_bytes = json.dumps(
            {
                "records": capture.records,
                "discovery_records": discovery_capture.records if discovery_capture else [],
            }
        ).encode()
        if len(dart_recording_bytes) > 256 * 1024:
            raise PreviewInputError
        _write_private(output, "dart-http-recording.json", dart_recording_bytes)
    anchors, _history = await _load_market_anchors_for_run(target_date)
    archive = repository_root.resolve() / "archive"
    projection = project_domestic_public_items(
        prepared.items,
        target_date=target_date,
        source_outcomes=report.outcomes,
        previous_closes=load_previous_domestic_anchor_closes(archive, target_date),
    )
    domestic = _build_kr_anchors_from_verdicts(
        tuple(verdict for _, verdict in projection.item_verdicts)
    )
    if domestic:
        anchors[DOMESTIC_EQUITY] = domestic
    anchors = _reconcile_anchor_closes(anchors, _snapshot_close_by_ticker(projection.public_items))
    routed = segment_items(projection.public_items)
    candidates = share_official_event_candidates(
        projection.public_items,
        {market: routed.for_segment(market) for market in SEGMENT_ORDER},
    )
    days = resolve_recent_days()
    recording = _ModelRecording() if record_model_io else None
    effective_runner = (
        _RecordingCodexRunner(cast(CodexRunner, runner), recording)
        if recording is not None
        else runner
    )
    input_manifest_hash = hashlib.sha256(
        json.dumps(
            {
                "segment": segment,
                "target_date": target_date.isoformat(),
                "clock": clock.isoformat(),
                "items": [item.model_dump(mode="json") for item in candidates[segment]],
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    contexts = (
        prepare_context_documents(
            select_event_input_items(
                candidates[segment],
                target_date=target_date,
                article_v2=article_profile != "role_v1",
            ),
            received_at=clock,
            article_passages=article_profile != "role_v1",
        )
        if record_model_io
        else ()
    )
    if record_model_io:
        source_snapshot = {
            "schema_version": 1,
            "segment": segment,
            "target_date": target_date.isoformat(),
            "clock": clock.isoformat(),
            "input_manifest_hash": input_manifest_hash,
            "items": [item.model_dump(mode="json") for item in candidates[segment]],
            "dart_discovery": discovery_summary,
            "dart_inputs": [
                item.model_dump(mode="json")
                for item in report.items
                if item.source_name == "dart-disclosure"
            ],
            "dart_prepared": [
                item.model_dump(mode="json")
                for item in prepared.items
                if item.source_name == "dart-disclosure"
            ],
            "source_outcomes": [
                {
                    "source_name": row.source_name,
                    "category": row.category,
                    "status": row.status,
                    "item_count": row.item_count,
                    "transient": row.transient,
                    "tier": row.tier,
                }
                for row in report.outcomes
            ],
            "failure_details_omitted": True,
            "contexts": [context.model_dump(mode="json") for context in contexts],
            "enrichment_outcomes": [row.model_dump(mode="json") for row in prepared.outcomes],
        }
        _write_source_snapshot(
            output,
            source_snapshot,
            chief_recording=article_profile == "chief_editor"
            and not official_body_preview
            and not dart_body_preview,
        )
    request = GenerationInput(
        event_context_documents=contexts,
        target_date=target_date,
        items=candidates[segment],
        segment=segment,
        runner=effective_runner,
        watchlist_config=load_watchlist(repository_root / DEFAULT_WATCHLIST_PATH),
        source_outcomes=report.outcomes,
        market_anchors=anchors.get(segment, ()),
        data_limited=routed.is_data_limited(segment),
        generation_policy=SEGMENT_GENERATION_POLICIES[segment],
        recent_context=load_recent_briefings(archive, target_date, days=days) if days else None,
        event_observed_at=clock,
        event_preparation_elapsed_s=time.monotonic() - preparation_started,
        event_baseline=baseline.receipts if baseline is not None else (),
        event_baseline_available=(
            native_baseline is not None
            and native_baseline.identity[segment].availability == "available"
            and native_baseline.stories.available
        )
        if document_schema == 3
        else baseline is not None,
        event_generation_policy=EventExecutionConfig(
            mode="preview", document_schema=3, profile=article_profile
        )
        if document_schema == 3
        else None,
        canonical_event_baseline=native_baseline.identity[segment].segment_receipts
        if native_baseline is not None
        else (),
        story_baseline=tuple(r for r in native_baseline.stories.records if r.segment == segment)
        if native_baseline is not None
        else (),
        event_collection_items=projection.public_items,
    )
    try:
        result = await preview_event_briefing(request)
    finally:
        if recording is not None:
            if any(part.is_symlink() for part in (output, *output.parents)):
                raise PreviewInputError
            _write_private(output, "model-recording.json", recording.encode())
    documents = result.finalized.documents
    if len(documents) > 1:
        raise ValueError("preview returned multiple documents")
    document = documents[0] if documents else None
    markdown = document.rendered_markdown.encode("utf-8") if document else b""
    if len(markdown) > _MAX_MARKDOWN_BYTES:
        raise ValueError("preview exceeds output limit")
    if document and hashlib.sha256(markdown).hexdigest() != document.markdown_sha256:
        raise ValueError("preview seal mismatch")
    native = result.generation.document
    if record_model_io and hasattr(native, "model_dump_json"):
        edition_bytes = native.model_dump_json().encode()
        if len(edition_bytes) > 128 * 1024:
            raise PreviewInputError
        _write_private(output, "edition.json", edition_bytes)
    trace = getattr(native, "article_generation_trace", None)
    readiness = getattr(native, "article_readiness", ())
    manifest: dict[str, object] = {
        "schema_version": 1,
        "mode": "preview",
        "dart_body_preview": dart_body_preview,
        "dart_discovery": discovery_summary,
        "dart_parser_profile": dart_parser_profile,
        "dart_parser_version": dart_parser_version,
        "slot_qualification_sha256": hashlib.sha256(
            slot_qualification.model_dump_json().encode()
        ).hexdigest()
        if slot_qualification
        else None,
        "article_profile": article_profile,
        "article_content_status": (
            "detailed_ready"
            if any(r.state == "detailed_ready" for r in readiness)
            else "brief_only"
            if readiness
            else "quiet"
            if getattr(getattr(native, "availability", None), "status", None) == "quiet"
            else "content_not_ready"
        )
        if article_profile != "role_v1"
        else None,
        "model_call_count": trace.calls
        if trace is not None
        else (1 if getattr(native, "documents", ()) else 0)
        if article_profile != "role_v1"
        else None,
        "classified_event_count": len(
            getattr(getattr(result.generation, "context_classification", None), "events", ())
        ),
        "input_manifest_hash": input_manifest_hash,
        "source_qualification_hash": (
            enrichment_qualification or EnrichmentQualification()
        ).policy_hash,
        "article_trace": trace.model_dump(mode="json") if trace is not None else None,
        "article_review_hashes": [
            hashlib.sha256(r.review.model_dump_json().encode()).hexdigest() for r in readiness
        ],
        "detailed_article_count": sum(r.state == "detailed_ready" for r in readiness),
        "human_review_status": "pending",
        "enrichment_request_count": prepared.request_count,
        "enrichment_outcomes": [r.model_dump(mode="json") for r in prepared.outcomes],
        "input_manifest_basis": "routed_source_items",
        "provider": "codex" if isinstance(runner, CodexRunner) else "claude",
        "target_date": target_date.isoformat(),
        "segment": segment,
        "observed_at": clock.isoformat(),
        "status": "sealed" if document else "blocked",
        "collected_item_count": len(report.items),
        "routed_item_count": len(candidates[segment]),
        "source_status_counts": {
            status: sum(row.status == status for row in report.outcomes)
            for status in ("ok", "zero", "failed")
        },
        "finalized_document_count": len(documents),
        "markdown_sha256": document.markdown_sha256 if document else None,
        "markdown_bytes": len(markdown),
        "event_coverage": result.event_coverage.model_dump(mode="json")
        if result.event_coverage is not None
        else None,
        "event_baseline_available": baseline is not None,
        "event_baseline_sha": baseline.baseline_sha if baseline is not None else None,
        "human_semantic_review": "pending",
        "publication_committed": False,
        "notification_sent": False,
        "production_cursor_written": False,
        "production_receipt_written": False,
    }
    if document_schema == 3:
        manifest["document_schema"] = 3
        manifest["event_baseline_available"] = native_baseline is not None
        manifest["event_baseline_sha"] = native_baseline.baseline_sha if native_baseline else None
        if document is not None and document.edition_view is not None:
            manifest["projection_sha256"] = document.edition_view.edition.projection_sha256
            manifest["terminal_event_count"] = len(document.edition_view.edition.events)
            manifest["availability"] = document.edition_view.edition.availability.status
    encoded = (json.dumps(manifest, ensure_ascii=True, sort_keys=True) + "\n").encode()
    if len(encoded) > _MAX_MANIFEST_BYTES:
        raise ValueError("preview manifest exceeds output limit")
    # Recheck every path component after the awaited network/model work.
    if any(part.is_symlink() for part in (output, *output.parents)):
        raise PreviewInputError
    if document:
        _write_private(output, "preview.md", markdown)
    agenda = getattr(result.generation, "chief_agenda", None)
    if agenda is not None:
        _write_private(output, "editor-agenda.json", agenda.model_dump_json().encode())
    _write_private(output, "manifest.json", encoded)
    return manifest


def main(argv: list[str] | None = None) -> int:
    # Library diagnostics may contain source text; the CLI emits only this
    # bounded manifest or a fixed error. Credentials remain owned by Claude.
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        args = _parse_args(argv)
        manifest = asyncio.run(
            run_preview(
                target_date=args.target_date,
                segment=cast(MarketSegment, args.segment),
                output_dir=args.output_dir,
                baseline_sha=args.baseline_sha,
                document_schema=args.document_schema,
                article_profile=args.article_profile,
                official_body_preview=args.official_body_preview,
                dart_body_preview=getattr(args, "dart_body_preview", False),
                dart_parser_profile=getattr(args, "dart_parser_profile", "price"),
                dart_parser_version=getattr(args, "dart_parser_version", "v1"),
                record_model_io=args.record_model_io,
            )
        )
        print(json.dumps(manifest, ensure_ascii=True, sort_keys=True))
        return 0 if manifest["status"] == "sealed" else 3
    except PreviewInputError:
        print('{"status":"rejected","code":"preview.input_invalid"}')
        return 2
    except Exception as exc:
        print(json.dumps(_failure_manifest(exc), ensure_ascii=True, sort_keys=True))
        return 1
    finally:
        logging.disable(previous_logging)


if __name__ == "__main__":
    raise SystemExit(main())
