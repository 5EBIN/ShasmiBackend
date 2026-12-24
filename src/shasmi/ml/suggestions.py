"""ML seams: suggestions a model proposes and a person accepts (AGENTS invariant 3).

A suggestion is a proposed Command (rate match from past analyses, item classification, rows extracted
from a document) plus the model's explanation. Models only propose; nothing is written until a person
accepts it, and then the proposed command runs through the command bus with that person's own
permissions, so the engine still computes every rate and total. No models or paid services here:
`SuggesterPort` and `SuggestionStorePort` are seams with in-memory fakes; real adapters and the
`suggestions` table come later.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from pydantic import Field, field_validator

from shasmi.api.types import Ratio, StrictModel
from shasmi.core.canon import CanonError, canon_value
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.bus import CommandBus, IdempotentRequest, Outcome
from shasmi.platform.envelope import ActorKind, Command
from shasmi.platform.idempotency import request_hash
from shasmi.platform.uow import Caller, Runtime

__all__ = [
    "AcceptSuggestion",
    "FakeSuggester",
    "InMemorySuggestionStore",
    "Proposal",
    "Status",
    "SuggesterPort",
    "Suggestion",
    "SuggestionKind",
    "SuggestionStorePort",
    "accept",
    "dismiss",
]


class SuggestionKind(StrEnum):
    """What a model may propose: matching, classifying and extracting, never computing."""

    RATE_MATCH = "RATE_MATCH"  # reuse a past rate analysis for a similar item
    CLASSIFY_ITEM = "CLASSIFY_ITEM"  # trade, section or unit for an item
    EXTRACT_ROWS = "EXTRACT_ROWS"  # BOQ rows read from a document


class Status(StrEnum):
    """Lifecycle of a suggestion."""

    OPEN = "OPEN"
    ACCEPTED = "ACCEPTED"
    DISMISSED = "DISMISSED"


class Proposal(StrictModel):
    """The command a person would run by accepting. Numbers are decimal strings, never floats."""

    type: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$", max_length=80)
    version: int = Field(ge=1)
    project_id: UUID | None = None
    expected_version: int | None = Field(default=None, ge=1)
    payload: dict[str, Any]

    @field_validator("payload")
    @classmethod
    def _no_floats(cls, v: dict[str, Any]) -> dict[str, Any]:
        try:
            canon_value(v)
        except CanonError as exc:  # a float from a model would turn into a wrong rate
            raise ValueError(str(exc)) from exc
        return v


class Suggestion(StrictModel):
    """One proposal with the model's explanation, shown to the user beside the item."""

    id: UUID
    org_id: UUID
    project_id: UUID | None
    kind: SuggestionKind
    subject_id: UUID | None  # the item or node it is about
    proposal: Proposal
    explanation: str = Field(max_length=2000)
    model: str = Field(max_length=80)  # model id and version, for the audit trail
    score: Ratio | None = None
    status: Status = Status.OPEN
    created_at: datetime
    decided_by: UUID | None = None
    command_id: UUID | None = None  # client_command_id of the accepted command


class AcceptSuggestion(StrictModel):
    """Request body: accept one suggestion as one command."""

    suggestion_id: UUID
    client_command_id: UUID


@runtime_checkable
class SuggesterPort(Protocol):
    """Produces suggestions for a subject (embeddings, rerank and LLM extraction sit behind it)."""

    def suggest(
        self, org_id: UUID, project_id: UUID | None, subject: Mapping[str, object]
    ) -> list[Suggestion]:
        """Suggestions for one subject, best first."""
        ...


@runtime_checkable
class SuggestionStorePort(Protocol):
    """Where suggestions live until a person decides."""

    def put(self, items: Sequence[Suggestion]) -> None:
        """Store new suggestions."""
        ...

    def get(self, org_id: UUID, suggestion_id: UUID) -> Suggestion | None:
        """One suggestion of the org, or None."""
        ...

    def replace(self, item: Suggestion) -> None:
        """Save a decided suggestion."""
        ...


class FakeSuggester:
    """Returns canned suggestions for every subject."""

    def __init__(self, items: Sequence[Suggestion] = ()) -> None:
        self._items = list(items)

    def suggest(
        self, org_id: UUID, project_id: UUID | None, subject: Mapping[str, object]
    ) -> list[Suggestion]:
        """The canned suggestions of this org and project."""
        return [s for s in self._items if s.org_id == org_id and s.project_id == project_id]


class InMemorySuggestionStore:
    """Dict-backed store for tests and desktop-lite until the table exists."""

    def __init__(self) -> None:
        self._items: dict[tuple[UUID, UUID], Suggestion] = {}

    def put(self, items: Sequence[Suggestion]) -> None:
        """Store new suggestions."""
        for s in items:
            self._items[(s.org_id, s.id)] = s

    def get(self, org_id: UUID, suggestion_id: UUID) -> Suggestion | None:
        """One suggestion of the org."""
        return self._items.get((org_id, suggestion_id))

    def replace(self, item: Suggestion) -> None:
        """Save a decided suggestion."""
        self._items[(item.org_id, item.id)] = item


def _open(store: SuggestionStorePort, caller: Caller, suggestion_id: UUID) -> Suggestion:
    if caller.kind is not ActorKind.USER:
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Only a person can decide on a suggestion")
    s = store.get(caller.org_id, suggestion_id)
    if s is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if s.status is not Status.OPEN:
        raise ShasmiError(ProblemType.CONFLICT_STALE_VERSION, "This suggestion was already decided")
    return s


def accept(
    rt: Runtime, caller: Caller, bus: CommandBus, store: SuggestionStorePort, req: AcceptSuggestion
) -> Outcome:
    """Run the proposed command as the person accepting it; a stale proposal fails with 409 as usual."""
    s = _open(store, caller, req.suggestion_id)
    p = s.proposal
    cmd = Command(
        type=p.type, version=p.version, client_command_id=req.client_command_id, org_id=caller.org_id,
        project_id=p.project_id, expected_version=p.expected_version, issued_at=rt.clock.now(),
        payload=p.payload,
    )  # fmt: skip
    key = f"suggestion:{s.id}"  # a retried accept replays instead of running twice
    out = bus.dispatch(rt, caller, cmd, IdempotentRequest(key, request_hash("POST", key, cmd.payload)))
    store.replace(
        s.model_copy(
            update={
                "status": Status.ACCEPTED,
                "decided_by": caller.user_id,
                "command_id": cmd.client_command_id,
            }
        )
    )
    return out


def dismiss(store: SuggestionStorePort, caller: Caller, suggestion_id: UUID) -> Suggestion:
    """Mark a suggestion dismissed; nothing is written to the project."""
    s = _open(store, caller, suggestion_id)
    done = s.model_copy(update={"status": Status.DISMISSED, "decided_by": caller.user_id})
    store.replace(done)
    return done
