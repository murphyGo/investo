"""Structured briefing generation boundary contracts."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from investo.briefing._core.orchestration import GenerationPolicy
from investo.briefing.claude_code import ClaudeRunner, RetryBudget
from investo.briefing.context import RecentBriefingsContext
from investo.briefing.event_input import CandidateObservation
from investo.briefing.lineage import MacroLineageTrace
from investo.briefing.market_anchor import MarketAnchor
from investo.briefing.segments import MarketSegment
from investo.briefing.watchlist import WatchlistConfig
from investo.models import Briefing, BriefingCarryover, NormalizedItem, SourceOutcome
from investo.models.bundle_context import BundleContext
from investo.models.chief_editor import ChiefEditorialAgenda
from investo.models.event_config import EventGenerationPolicy
from investo.models.event_context import (
    ContextClassificationResult,
    ContextPreparationObservation,
    EventContextDocument,
    EventSupportVector,
)
from investo.models.event_document import EditorialPlan, EventEditionDraft
from investo.models.event_identity import CanonicalEventReceipt
from investo.models.event_narratives import EventGenerationPayload
from investo.models.event_quality import EventStageReceipt
from investo.models.event_story import StoryRecord
from investo.models.events import EventIdentityReceipt, EventSelectionPlan
from investo.models.news_window import NewsWindowConsumption, NewsWindowPlan

EditorialPlanObserver = Callable[[EditorialPlan, ChiefEditorialAgenda | None], None]


@dataclass(frozen=True, slots=True)
class GenerationInput:
    target_date: date
    items: tuple[NormalizedItem, ...]
    watchlist_config: WatchlistConfig
    runner: ClaudeRunner | None = None
    budget: RetryBudget | None = None
    segment: MarketSegment | None = None
    data_limited: bool = False
    source_outcomes: tuple[SourceOutcome, ...] = ()
    recent_context: RecentBriefingsContext | None = None
    carryover: BriefingCarryover | None = None
    market_anchors: tuple[MarketAnchor, ...] = ()
    generation_policy: GenerationPolicy | None = None
    bundle_context: BundleContext | None = None
    fact_context_block: str = ""
    archive_root: Path | None = None
    macro_lineage_all_items: tuple[NormalizedItem, ...] | None = None
    event_observed_at: datetime | None = None
    event_preparation_elapsed_s: float = 0
    event_baseline: tuple[EventIdentityReceipt, ...] = ()
    event_baseline_available: bool = True
    event_collection_items: tuple[NormalizedItem, ...] | None = None
    news_window_consumptions: tuple[NewsWindowConsumption, ...] = ()
    news_window_plan: NewsWindowPlan | None = None
    event_generation_policy: EventGenerationPolicy | None = None
    match_editor_candidates: bool = False
    observe_editorial_plan: EditorialPlanObserver | None = None
    event_context_documents: tuple[EventContextDocument, ...] = ()
    canonical_event_baseline: tuple[CanonicalEventReceipt, ...] = ()
    story_baseline: tuple[StoryRecord, ...] = ()

    def __init__(
        self,
        *,
        target_date: date,
        items: Sequence[NormalizedItem],
        watchlist_config: WatchlistConfig,
        runner: ClaudeRunner | None = None,
        budget: RetryBudget | None = None,
        segment: MarketSegment | None = None,
        data_limited: bool = False,
        source_outcomes: Sequence[SourceOutcome] = (),
        recent_context: RecentBriefingsContext | None = None,
        carryover: BriefingCarryover | None = None,
        market_anchors: Sequence[MarketAnchor] = (),
        generation_policy: GenerationPolicy | None = None,
        bundle_context: BundleContext | None = None,
        fact_context_block: str = "",
        archive_root: Path | None = None,
        macro_lineage_all_items: Sequence[NormalizedItem] | None = None,
        event_observed_at: datetime | None = None,
        event_preparation_elapsed_s: float = 0,
        event_baseline: tuple[EventIdentityReceipt, ...] = (),
        event_baseline_available: bool = True,
        event_collection_items: Sequence[NormalizedItem] | None = None,
        news_window_consumptions: Sequence[NewsWindowConsumption] = (),
        news_window_plan: NewsWindowPlan | None = None,
        event_generation_policy: EventGenerationPolicy | None = None,
        match_editor_candidates: bool = False,
        observe_editorial_plan: EditorialPlanObserver | None = None,
        event_context_documents: Sequence[EventContextDocument] = (),
        canonical_event_baseline: Sequence[CanonicalEventReceipt] = (),
        story_baseline: Sequence[StoryRecord] = (),
    ) -> None:
        object.__setattr__(self, "news_window_plan", news_window_plan)
        object.__setattr__(self, "event_generation_policy", event_generation_policy)
        object.__setattr__(self, "match_editor_candidates", match_editor_candidates)
        object.__setattr__(self, "observe_editorial_plan", observe_editorial_plan)
        object.__setattr__(self, "event_context_documents", tuple(event_context_documents))
        object.__setattr__(self, "canonical_event_baseline", tuple(canonical_event_baseline))
        object.__setattr__(self, "story_baseline", tuple(story_baseline))
        object.__setattr__(self, "news_window_consumptions", tuple(news_window_consumptions))
        import math

        if not math.isfinite(event_preparation_elapsed_s) or event_preparation_elapsed_s < 0:
            raise ValueError("invalid event preparation elapsed time")
        object.__setattr__(self, "event_preparation_elapsed_s", event_preparation_elapsed_s)
        object.__setattr__(self, "event_observed_at", event_observed_at)
        object.__setattr__(self, "event_baseline", event_baseline)
        object.__setattr__(self, "event_baseline_available", event_baseline_available)
        object.__setattr__(
            self,
            "event_collection_items",
            None if event_collection_items is None else tuple(event_collection_items),
        )
        object.__setattr__(self, "target_date", target_date)
        object.__setattr__(self, "items", tuple(items))
        object.__setattr__(self, "watchlist_config", watchlist_config)
        object.__setattr__(self, "runner", runner)
        object.__setattr__(self, "budget", budget)
        object.__setattr__(self, "segment", segment)
        object.__setattr__(self, "data_limited", data_limited)
        object.__setattr__(self, "source_outcomes", tuple(source_outcomes))
        object.__setattr__(self, "recent_context", recent_context)
        object.__setattr__(self, "carryover", carryover)
        object.__setattr__(self, "market_anchors", tuple(market_anchors))
        object.__setattr__(self, "generation_policy", generation_policy)
        object.__setattr__(self, "bundle_context", bundle_context)
        object.__setattr__(self, "fact_context_block", fact_context_block)
        object.__setattr__(self, "archive_root", archive_root)
        object.__setattr__(
            self,
            "macro_lineage_all_items",
            None if macro_lineage_all_items is None else tuple(macro_lineage_all_items),
        )


@dataclass(frozen=True, slots=True)
class GenerationResult:
    briefing: Briefing
    macro_lineage: tuple[MacroLineageTrace, ...] = ()
    event_plan: EventSelectionPlan | None = None
    event_observation: CandidateObservation | None = None
    event_payload: EventGenerationPayload | None = None
    event_stage_receipts: tuple[EventStageReceipt, ...] = ()
    news_window_consumptions: tuple[NewsWindowConsumption, ...] = ()
    context_classification: ContextClassificationResult | None = None
    event_support_vectors: tuple[EventSupportVector, ...] = ()
    context_preparation: ContextPreparationObservation | None = None

    @property
    def document(self) -> Briefing:
        return self.briefing


@dataclass(frozen=True, slots=True)
class NativeEventGenerationResult:
    document: EventEditionDraft
    context_classification: ContextClassificationResult
    event_support_vectors: tuple[EventSupportVector, ...]
    asset_selection_terms: tuple[str, ...] = ()
    event_stage_receipts: tuple[EventStageReceipt, ...] = ()
    news_window_consumptions: tuple[NewsWindowConsumption, ...] = ()
    context_preparation: ContextPreparationObservation | None = None
    macro_lineage: tuple[MacroLineageTrace, ...] = ()
    event_plan: EventSelectionPlan | None = None
    event_observation: CandidateObservation | None = None
    event_payload: EventGenerationPayload | None = None

    chief_agenda: ChiefEditorialAgenda | None = None

    @property
    def briefing(self) -> Briefing:
        raise TypeError("native event generation has no legacy Briefing")


GenerationOutcome = GenerationResult | NativeEventGenerationResult


__all__ = [
    "GenerationInput",
    "GenerationResult",
]
