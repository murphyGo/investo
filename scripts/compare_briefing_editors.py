#!/usr/bin/env python3
"""Run the existing private v3 preview twice on one captured source-evidence.json.

Use --check-input to inspect the frozen input without a model. For a paired run
provide a dedicated local Codex auth directory, the reviewed CLI and one model.
Give the blind/ folder to readers. comparison.json contains the assignment key.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal, get_args

from pydantic import TypeAdapter

import investo
from investo._internal.llm_config import LlmExecutionConfig
from investo.briefing.claude_code import ClaudeRunner, RetryBudget
from investo.briefing.codex_cli import CodexRunner
from investo.briefing.codex_policy import CODEX_VERSION
from investo.briefing.generation_contract import (
    EditorialPlanObserver,
    GenerationInput,
    NativeEventGenerationResult,
)
from investo.briefing.segments import build_segment_coverage
from investo.briefing.watchlist import WatchlistConfig
from investo.models import NormalizedItem, SourceOutcome
from investo.models.chief_editor import ChiefEditorialAgenda
from investo.models.event_config import EventExecutionConfig
from investo.models.event_context import EventContextDocument
from investo.models.event_document import EditorialPlan
from investo.models.segments import MarketSegment
from investo.orchestrator.event_preview import preview_event_briefing
from investo.orchestrator.event_publication import EventV3Baseline

if TYPE_CHECKING or __package__:
    from scripts import preview_event_briefing as private_preview
else:  # Direct "python scripts/compare_briefing_editors.py" entry.
    import preview_event_briefing as private_preview

ROOT = Path(__file__).resolve().parents[1]
Policy = Literal["article_v2", "chief_editor"]
POLICIES: tuple[Policy, Policy] = ("article_v2", "chief_editor")
BUDGET_SECONDS = 3900


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _source_identity() -> dict[str, object]:
    package = Path(investo.__file__).resolve().parent
    files = {
        f"src/investo/{p.relative_to(package).as_posix()}": _sha(p.read_bytes())
        for p in package.rglob("*.py")
    }
    for script in (Path(__file__), Path(private_preview.__file__)):
        files[f"scripts/{script.name}"] = _sha(script.read_bytes())
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD^{commit}"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout.strip()
    return {"git_head": head, "sha256": _sha(_json(files)), "file_sha256": files}


def _json(data: object) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


@dataclass(frozen=True)
class FrozenInput:
    segment: MarketSegment
    target_date: date
    clock: datetime
    items: tuple[NormalizedItem, ...]
    contexts: tuple[EventContextDocument, ...]
    outcomes: tuple[SourceOutcome, ...]
    omitted_skips: int
    items_sha256: str
    snapshot_sha256: str
    history: EventV3Baseline | None = None
    history_manifest_sha256: str | None = None

    @classmethod
    def read(cls, path: Path, *, history_checkout: Path | None = None) -> FrozenInput:
        with path.open("rb") as stream:
            raw = stream.read(private_preview.MAX_FROZEN_SOURCE_BYTES + 1)
        if len(raw) > private_preview.MAX_FROZEN_SOURCE_BYTES:
            raise ValueError("oversized source snapshot")
        obj = json.loads(raw)
        fields = {key: obj[key] for key in ("clock", "segment", "target_date", "items")}
        digest = _sha(_json(fields))
        clock = datetime.fromisoformat(obj["clock"])
        if (
            type(obj["schema_version"]) is not int
            or obj["schema_version"] != 1
            or digest != obj["input_manifest_hash"]
            or obj["segment"] not in get_args(MarketSegment)
            or clock.utcoffset() is None
        ):
            raise ValueError("invalid frozen input")

        history = None
        manifest_digest = None
        if history_checkout is not None:
            with path.with_name("manifest.json").open("rb") as stream:
                raw_manifest = stream.read(16385)
            if len(raw_manifest) > 16384:
                raise ValueError("oversized capture manifest")
            manifest = json.loads(raw_manifest)
            sha = manifest.get("event_baseline_sha")
            if (
                manifest.get("document_schema") != 3
                or manifest.get("mode") != "preview"
                or manifest.get("event_baseline_available") is not True
                or not isinstance(sha, str)
                or manifest.get("segment") != obj["segment"]
                or manifest.get("target_date") != obj["target_date"]
                or manifest.get("input_manifest_basis") != "routed_source_items"
                or manifest.get("input_manifest_hash") != digest
                or datetime.fromisoformat(manifest["observed_at"]) != clock
            ):
                raise ValueError("history manifest does not identify this capture")
            history = private_preview._preview_native_baseline(
                history_checkout.resolve(strict=True),
                sha,
                clock,
                date.fromisoformat(obj["target_date"]),
                local_only=True,
            )
            if (
                history is None
                or history.baseline_sha != sha
                or history.identity[obj["segment"]].availability != "available"
                or not history.stories.available
            ):
                raise ValueError("captured history cannot be restored")
            manifest_digest = _sha(raw_manifest)

        outcomes = []
        omitted_skips = 0
        for row in obj["source_outcomes"]:
            # Older captures deliberately omitted failure and skip reasons. A
            # skipped source without a reason cannot be a typed SourceOutcome.
            # Keep its limitation and its count without inventing a provider cause.
            if row["status"] == "skipped" and not row.get("skip_reason"):
                omitted_skips += 1
                continue
            if row["status"] == "failed" and not row.get("failure_reason"):
                row = {**row, "failure_reason": "녹화에서 사유 생략"}
            outcomes.append(SourceOutcome(**row))
        return cls(
            obj["segment"],
            date.fromisoformat(obj["target_date"]),
            clock,
            TypeAdapter(tuple[NormalizedItem, ...]).validate_json(_json(obj["items"])),
            TypeAdapter(tuple[EventContextDocument, ...]).validate_json(_json(obj["contexts"])),
            tuple(outcomes),
            omitted_skips,
            digest,
            _sha(raw),
            history,
            manifest_digest,
        )

    def request(
        self, policy: Policy, runner: ClaudeRunner, observe: EditorialPlanObserver
    ) -> GenerationInput:
        return GenerationInput(
            target_date=self.target_date,
            segment=self.segment,
            items=tuple(i.model_copy(deep=True) for i in self.items),
            source_outcomes=self.outcomes,
            event_context_documents=self.contexts,
            data_limited=bool(self.omitted_skips)
            or build_segment_coverage(self.segment, self.items).status != "normal",
            event_observed_at=self.clock,
            event_baseline_available=self.history is not None,
            canonical_event_baseline=(
                self.history.identity[self.segment].segment_receipts if self.history else ()
            ),
            story_baseline=(
                tuple(r for r in self.history.stories.records if r.segment == self.segment)
                if self.history
                else ()
            ),
            watchlist_config=WatchlistConfig(),
            budget=RetryBudget(total_budget_s=BUDGET_SECONDS),
            runner=runner,
            event_generation_policy=EventExecutionConfig(
                mode="preview", document_schema=3, profile=policy
            ),
            match_editor_candidates=True,
            observe_editorial_plan=observe,
        )

    def describe(self) -> dict[str, object]:
        return {
            "market": self.segment,
            "date": self.target_date.isoformat(),
            "observed_at": self.clock.isoformat(),
            "routed_items": len(self.items),
            "prepared_documents": len(self.contexts),
            "routed_input_sha256": self.items_sha256,
            "source_snapshot_sha256": self.snapshot_sha256,
            "skipped_sources_with_omitted_reason": self.omitted_skips,
            "history_basis": "verified_capture_checkout"
            if self.history
            else "unavailable_in_capture",
            "history_sha": self.history.baseline_sha if self.history else None,
            "history_metadata_sha256": self.history.metadata_hash if self.history else None,
            "history_manifest_sha256": self.history_manifest_sha256,
            "market_anchors": "unavailable_in_capture",
        }


class _MeasuredRunner:
    def __init__(self, runner: ClaudeRunner):
        self.runner = runner
        self.calls = 0
        self.transmitted_sha256: str | None = None
        self.deadline = time.monotonic() + BUDGET_SECONDS

    def __call__(
        self,
        args: list[str],
        *,
        capture_output: bool,
        text: bool,
        timeout: float,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls += 1
        if self.calls == 1 and input is not None:
            # Include required IDs as well as every transmitted document and span.
            _, marker, context = input.partition("Transmitted context:\n")
            if marker and "\nRequired actual item IDs:" in context:
                self.transmitted_sha256 = _sha(context.encode())
        return self.runner(
            args, capture_output=capture_output, text=text, timeout=timeout, input=input
        )


def _observe_plan(
    row: dict[str, object], plan: EditorialPlan, agenda: ChiefEditorialAgenda | None
) -> None:
    # Only the chief policy binds all classified event IDs before placement/budget filters.
    row["classified_event_ids"] = [event.event_id for event in agenda.selected] if agenda else None
    if agenda is not None:
        row["classified_event_count"] = len(agenda.selected)
    row["planned_events"] = [
        {"event_id": e.event_id, "placement": e.placement} for e in plan.events
    ]
    row["plan_exclusions"] = list(plan.exclusions)
    row["chief_agenda"] = agenda.model_dump(mode="json") if agenda else None


async def compare(
    frozen: FrozenInput,
    *,
    model: str,
    runner_for_arm: Callable[[Policy], AbstractContextManager[ClaudeRunner]],
    output_dir: Path,
    repository_root: Path = ROOT,
    basis: Literal["live_codex", "offline_fixture"] = "offline_fixture",
) -> dict[str, object]:
    output = private_preview._private_path(
        output_dir,
        repository_root,
        artifact_names=("blind/A.md", "blind/B.md", "blind/review.md", "comparison.json"),
    )
    implementation = _source_identity()
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    blind = output / "blind"
    blind.mkdir(mode=0o700)
    rng = secrets.SystemRandom()
    execution_order = list(POLICIES)
    rng.shuffle(execution_order)
    labels = ["A", "B"]
    rng.shuffle(labels)
    results = []
    sealed_bytes = {}
    fingerprints: list[str | None] = []
    calls_by_arm: list[int] = []
    for profile, label in zip(execution_order, labels, strict=True):
        started = time.monotonic()
        row: dict[str, object] = {
            "policy": profile,
            "blind_label": label,
            "terminal_event_count": None,
            "planned_events": None,
            "plan_exclusions": None,
            "chief_agenda": None,
        }
        measured = None
        markdown = "이 판의 시황을 확정하지 못했습니다.\n".encode()
        try:
            with runner_for_arm(profile) as runner:
                measured = _MeasuredRunner(runner)
                request = frozen.request(profile, measured, partial(_observe_plan, row))
                preview = await preview_event_briefing(request)
            generation = preview.generation
            if not isinstance(generation, NativeEventGenerationResult):
                raise ValueError("expected native preview")
            row["classified_event_count"] = len(generation.context_classification.events)
            documents = preview.finalized.documents
            document = documents[0] if len(documents) == 1 else None
            view = document.edition_view if document else None
            if document is None or view is None:
                row["status"] = "blocked"
            else:
                article_bytes = document.rendered_markdown.encode()
                if _sha(article_bytes) != document.markdown_sha256:
                    raise ValueError("seal mismatch")
                edition = view.edition
                markdown = article_bytes
                row.update(
                    status="sealed",
                    markdown_sha256=document.markdown_sha256,
                    terminal_event_count=len(edition.events),
                    detailed_event_count=sum(e.article_kind == "detailed" for e in edition.events),
                    terminal_event_ids=[event.event_id for event in edition.events],
                    availability=edition.availability.status,
                )
        except Exception as exc:
            row.update(private_preview._failure_manifest(exc))

        row["elapsed_seconds"] = round(time.monotonic() - started, 3)
        calls = measured.calls if measured else 0
        fingerprint = measured.transmitted_sha256 if measured else None
        row["model_calls"] = calls
        row["transmitted_context_sha256"] = fingerprint
        sealed_bytes[label] = markdown
        fingerprints.append(fingerprint)
        calls_by_arm.append(calls)
        results.append(row)

    # Missing/unequal treatment material invalidates the blinded preference
    # comparison. Keep both failures in the preassigned input's denominator.
    same_context = (fingerprints[0] is not None and fingerprints[0] == fingerprints[1]) or (
        not frozen.contexts
        and calls_by_arm == [0, 0]
        and all(r.get("status") == "sealed" for r in results)
    )
    final_identity = _source_identity()
    code_matched = implementation["sha256"] == final_identity["sha256"]
    both_have_articles = all(
        r.get("status") == "sealed" and bool(r.get("terminal_event_count")) for r in results
    )
    report: dict[str, object] = {
        **frozen.describe(),
        "basis": basis,
        "model": model,
        "provider": "codex" if basis == "live_codex" else "fixture",
        "qualified_codex_cli_version": CODEX_VERSION if basis == "live_codex" else None,
        "implementation": implementation,
        "final_implementation_sha256": final_identity["sha256"],
        "implementation_matched": code_matched,
        "budget_seconds_per_arm": BUDGET_SECONDS,
        "max_calls_per_arm": 5,
        "cash_cost": None,
        "watchlist": "empty_for_both_policies",
        "material_matched": same_context,
        "both_sealed": all(row["status"] == "sealed" for row in results),
        "paired_articles_available": same_context and both_have_articles,
        "reader_preference_eligible": (
            basis == "live_codex" and code_matched and same_context and both_have_articles
        ),
        "human_review": "pending",
        "publication": False,
        "notification": False,
        "ledger_write": False,
        "arms": results,
    }
    review_form = (
        f"# {frozen.target_date.isoformat()} · {frozen.segment} 시황 비교\n\n"
        "A.md와 B.md를 읽고 원문 출처를 확인하십시오. 중요한 사건을 놓쳤거나 "
        "근거보다 강한 해석을 쓴 곳은 문장과 함께 적어 주세요.\n\n"
        "- 첫 기사로 고른 사건과 순서가 적절한가?\n"
        "- 시장에 중요한 이유와 확인된 사실이 구별되는가?\n"
        "- 중요한 반례나 후속 질문이 있는가? 같은 설명이 반복되는가?\n"
        "- 원문에서 사실·시점·수치·시장 반응을 확인할 수 있는가?\n\n"
        "선호(A / B / 동률 / 판단 보류)와 이유를 적으세요. 자료 제한 안내·실패만 "
        "있는 쌍은 기사 선호를 채점하지 않습니다.\n"
    )
    if any(part.is_symlink() for part in (blind, *blind.parents)):
        raise private_preview.PreviewInputError
    for label, article in sealed_bytes.items():
        private_preview._write_private(blind, f"{label}.md", article)
    private_preview._write_private(blind, "review.md", review_form.encode())
    private_preview._write_private(output, "comparison.json", _json(report))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--snapshot", required=True, type=Path, help="Private source-evidence.json."
    )
    parser.add_argument(
        "--check-input", action="store_true", help="Validate input without a model."
    )
    parser.add_argument(
        "--history-checkout",
        type=Path,
        help="Local checkout at the exact event_baseline_sha in the sibling manifest.json.",
    )
    parser.add_argument("--output-dir", type=Path, help="New ignored directory below .tmp/.")
    parser.add_argument("--codex-home", type=Path, help="Dedicated authenticated Codex directory.")
    parser.add_argument(
        "--codex-binary", default="codex", help=f"Qualified codex-cli {CODEX_VERSION}."
    )
    parser.add_argument("--model", help="Explicit Codex model name for both policies.")
    args = parser.parse_args(argv)
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        frozen = FrozenInput.read(args.snapshot, history_checkout=args.history_checkout)
        if args.check_input:
            print(json.dumps(frozen.describe(), ensure_ascii=True))
            return 0
        if not (args.model and args.codex_home and args.output_dir):
            parser.error("paired runs require --model, --codex-home and --output-dir")
        config = LlmExecutionConfig("codex", args.model)
        binary = shutil.which(args.codex_binary)
        if not binary:
            raise ValueError("codex binary unavailable")

        version = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
        if version != f"codex-cli {CODEX_VERSION}":
            print('{"status":"rejected","code":"comparison.codex_version_mismatch"}')
            return 2

        @contextmanager
        def arm_runner(_policy: Policy) -> Iterator[ClaudeRunner]:
            runner = CodexRunner(
                config, args.codex_home, deadline=time.monotonic() + BUDGET_SECONDS, binary=binary
            )
            try:
                yield runner
            finally:
                runner.close()

        report = asyncio.run(
            compare(
                frozen,
                model=args.model,
                runner_for_arm=arm_runner,
                output_dir=args.output_dir,
                basis="live_codex",
            )
        )
        print(json.dumps({"status": "complete", "material_matched": report["material_matched"]}))
        return (
            0
            if report["material_matched"]
            and report["implementation_matched"]
            and report["both_sealed"]
            else 3
        )
    except Exception:
        print('{"status":"rejected","code":"comparison.input_or_runtime_invalid"}')
        return 2
    finally:
        logging.disable(previous_logging)


if __name__ == "__main__":
    raise SystemExit(main())
