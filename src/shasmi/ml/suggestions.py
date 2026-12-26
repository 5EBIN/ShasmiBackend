"""ML seams: suggestions a model proposes and a person accepts (AGENTS invariant 3).

A suggestion is a proposed Command (rate match from past analyses, item classification, rows extracted
from a document) plus the model's explanation, stored in `suggestions` (migration 0008). Models only
propose; nothing changes until a person accepts. Accepting runs the proposed command through the command
bus with that person's own permissions (so the engine still computes every rate and total), and the
suggestion is marked ACCEPTED in that same transaction. `SuggesterPort` is the model seam; no models or
paid services here, only `FakeSuggester`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Protocol, runtime_checkable
from uuid import UUID

from pydantic import Field, field_validator

from shasmi.adapters.ml import repo
from shasmi.api.types import Ratio, StrictModel
from shasmi.core.canon import CanonError, canon_value
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.bus import CommandBus, DispatchOptions, Outcome
from shasmi.platform.envelope import ActorKind, Command
from shasmi.platform.uow import Caller, Runtime, UnitOfWork, transaction

__all__ = [
    "PERMISSION",
    "AcceptSuggestion",
    "FakeSuggester",
    "Proposal",
    "Status",
    "SuggesterPort",
    "Suggestion",
    "SuggestionKind",
    "accept",
    "dismiss",
    "open_for",
    "propose",
    "store",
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
    # Named ways to accept (one button each): fields merged over `payload` when that option is chosen.
    options: dict[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")], dict[str, Any]] = Field(
        default_factory=dict, max_length=8
    )

    @field_validator("payload", "options")
    @classmethod
    def _no_floats(cls, v: dict[str, Any]) -> dict[str, Any]:
        try:
            canon_value(v)
        except CanonError as exc:  # a float from a model would turn into a wrong rate
            raise ValueError(str(exc)) from exc
        return v

    def chosen(self, option: str | None) -> dict[str, Any]:
        """The payload to run for an option (None: the payload as proposed); 422 for an unknown one."""
        if option is None:
            return self.payload
        if option not in self.options:
            raise ShasmiError(ProblemType.VALIDATION, "This suggestion has no such option")
        return self.payload | self.options[option]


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
    """Request body: accept one suggestion as one command, as proposed or with one of its options."""

    suggestion_id: UUID
    client_command_id: UUID
    option: str | None = None


@runtime_checkable
class SuggesterPort(Protocol):
    """Produces suggestions for a subject (embeddings, rerank and LLM extraction sit behind it)."""

    def suggest(
        self, org_id: UUID, project_id: UUID | None, subject: Mapping[str, object]
    ) -> list[Suggestion]:
        """Suggestions for one subject, best first."""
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


PERMISSION = "suggestion.accept"


def _row(r: dict[str, Any]) -> Suggestion:
    return Suggestion.model_validate(r)


def _person(caller: Caller) -> None:
    if caller.kind is not ActorKind.USER:
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Only a person can decide on a suggestion")


def _locked_open(uow: UnitOfWork, suggestion_id: UUID) -> Suggestion:
    """The suggestion, locked, if OPEN and the caller may decide on it; else 404/403/409."""
    r = repo.get_for_update(uow.session, uow.caller.org_id, suggestion_id)
    if r is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    s = _row(r)
    uow.require(PERMISSION, uow.project(s.project_id) if s.project_id else None)
    if s.status is not Status.OPEN:
        raise ShasmiError(ProblemType.CONFLICT_STALE_VERSION, "This suggestion was already decided")
    return s


def _decide(uow: UnitOfWork, s: Suggestion, status: Status, command_id: UUID | None) -> None:
    row = {"org": uow.caller.org_id, "id": s.id, "status": status.value, "by": uow.caller.user_id,
           "at": uow.now(), "cmd": command_id}  # fmt: skip
    if not repo.decide(uow.session, row):
        raise ShasmiError(ProblemType.CONFLICT_STALE_VERSION, "This suggestion was already decided")


def store(uow: UnitOfWork, items: Sequence[Suggestion]) -> None:
    """Store new OPEN suggestions of the caller's org inside the caller's unit of work."""
    for s in items:
        if s.org_id != uow.caller.org_id or s.status is not Status.OPEN:
            raise ShasmiError(ProblemType.VALIDATION, "Suggestions must be new and for this organisation")
        if s.project_id is not None:
            uow.project(s.project_id)
        repo.insert(
            uow.session,
            {"id": s.id, "org": s.org_id, "project": s.project_id, "kind": s.kind.value,
             "subject": s.subject_id, "proposal": s.proposal.model_dump(), "explanation": s.explanation,
             "model": s.model, "score": s.score, "at": s.created_at},
        )  # fmt: skip


def propose(rt: Runtime, caller: Caller, items: Sequence[Suggestion]) -> None:
    """Store a model's suggestions (from a job running as the requesting user); nothing else changes."""
    transaction(rt, caller, lambda uow: store(uow, items), commit=True)


def open_for(
    rt: Runtime, caller: Caller, project_id: UUID, subject_id: UUID | None = None
) -> list[Suggestion]:
    """Open suggestions of a project (or one item), best first."""
    return transaction(
        rt,
        caller,
        lambda uow: [_row(r) for r in repo.list_open(uow.session, caller.org_id, project_id, subject_id)],
    )


def accept(rt: Runtime, caller: Caller, bus: CommandBus, req: AcceptSuggestion) -> Outcome:
    """Run the proposed command as the person accepting it; a stale proposal fails with 409 as usual."""
    _person(caller)
    s = transaction(rt, caller, lambda uow: _locked_open(uow, req.suggestion_id))
    p = s.proposal
    cmd = Command(
        type=p.type, version=p.version, client_command_id=req.client_command_id, org_id=caller.org_id,
        project_id=p.project_id, expected_version=p.expected_version, issued_at=rt.clock.now(),
        payload=p.chosen(req.option),
    )  # fmt: skip

    def after(uow: UnitOfWork, out: Outcome) -> None:  # same transaction as the command
        _decide(uow, _locked_open(uow, s.id), Status.ACCEPTED, cmd.client_command_id)

    return bus.dispatch_with(rt, caller, cmd, DispatchOptions(after=after))


def dismiss(rt: Runtime, caller: Caller, suggestion_id: UUID) -> None:
    """Mark a suggestion dismissed; nothing is written to the project."""
    _person(caller)

    def run(uow: UnitOfWork) -> None:
        _decide(uow, _locked_open(uow, suggestion_id), Status.DISMISSED, None)

    transaction(rt, caller, run, commit=True)
