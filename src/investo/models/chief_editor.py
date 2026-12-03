"""Private, source-addressed record of the first editorial decision for one market."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Annotated, Literal, Self

from pydantic import Field, StrictInt, model_validator

from investo.models.events import Digest, EventId, EventModel

ChiefSelectionReason = Literal[
    "market_breadth",
    "material_change",
    "market_link",
    "counterpoint",
    "required_release",
    "distinct_development",
]
ChiefOmissionReason = Literal[
    "insufficient_evidence",
    "limited_market_relevance",
    "duplicate_coverage",
    "background_only",
    "no_new_development",
    "lower_priority",
]
_PromptItemId = Annotated[StrictInt, Field(ge=1, le=96)]


class ChiefOmittedItem(EventModel):
    item_id: _PromptItemId
    reason: ChiefOmissionReason


class ChiefSelectedEvent(EventModel):
    event_id: EventId
    item_ids: Annotated[tuple[_PromptItemId, ...], Field(min_length=1, max_length=4)]
    reason: ChiefSelectionReason


def accounts_for_prompt_items(
    selected: Iterable[int], omitted: Sequence[ChiefOmittedItem], *, expected_ids: Iterable[int]
) -> bool:
    selected_ids = set(selected)
    omitted_ids = {item.item_id for item in omitted}
    return (
        len(omitted_ids) == len(omitted)
        and selected_ids.isdisjoint(omitted_ids)
        and selected_ids | omitted_ids == set(expected_ids)
    )


class ChiefEditorialAgenda(EventModel):
    """Selection order before mechanical eligibility, packet budgets and final review."""

    document_keys: Annotated[tuple[tuple[Digest, Digest], ...], Field(max_length=96)]
    selected: Annotated[tuple[ChiefSelectedEvent, ...], Field(max_length=12)]
    omitted_items: Annotated[tuple[ChiefOmittedItem, ...], Field(max_length=96)]

    @model_validator(mode="after")
    def account_for_transmitted_documents(self) -> Self:
        if len(set(self.document_keys)) != len(self.document_keys):
            raise ValueError("repeated transmitted document")
        if len({event.event_id for event in self.selected}) != len(self.selected):
            raise ValueError("repeated selected event")
        if not accounts_for_prompt_items(
            (item for event in self.selected for item in event.item_ids),
            self.omitted_items,
            expected_ids=range(1, len(self.document_keys) + 1),
        ):
            raise ValueError("agenda does not account for transmitted documents")
        return self
