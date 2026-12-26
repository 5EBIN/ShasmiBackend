"""The events that can send email, and the outbox events modules write for them.

Topics are domain events in the outbox (`UnitOfWork.emit`); the relay hands them to `mail` handlers.
`post_contract.ipc_certified` is written by track T3 when an IPC is certified, with an `IpcCertified`
payload; the others are written here, from the approval commands.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from shasmi.platform.envelope import Command, Event
from shasmi.platform.uow import UnitOfWork

__all__ = [
    "APPROVAL_DECIDED",
    "APPROVAL_REQUESTED",
    "IPC_CERTIFIED",
    "MAIL_EVENTS",
    "ApprovalDecided",
    "ApprovalKind",
    "ApprovalRequested",
    "IpcCertified",
    "MailEvent",
    "Subject",
    "Verdict",
    "emit_decided",
    "emit_requested",
]

APPROVAL_REQUESTED = "approval.requested"
APPROVAL_DECIDED = "approval.decided"
IPC_CERTIFIED = "post_contract.ipc_certified"

ApprovalKind = Literal["ESTIMATE_LOCK", "LIBRARY_RATE", "AWARD"]


@dataclass(frozen=True, slots=True)
class MailEvent:
    """One event that can send email: its label in settings and whether it sends before a company picks."""

    label: str
    default_on: bool = True


# Sprint 3 decision 4 (design doc): these send email unless the company turns them off.
MAIL_EVENTS: dict[str, MailEvent] = {
    APPROVAL_REQUESTED: MailEvent("Someone asks you to approve"),
    APPROVAL_DECIDED: MailEvent("Your request is approved or rejected"),
    IPC_CERTIFIED: MailEvent("An interim payment certificate is certified"),
}


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ApprovalRequested(_Payload):
    """Someone asked for an approval. `permission` on the project (or the company when no project) is
    what approving needs; `request_id` is the approval request, or the package for an award."""

    kind: ApprovalKind
    request_id: UUID
    project_id: UUID | None
    subject: str
    permission: str
    requested_by: UUID


class ApprovalDecided(_Payload):
    """An approval was decided."""

    kind: ApprovalKind
    request_id: UUID
    project_id: UUID | None
    subject: str
    state: Literal["APPROVED", "REJECTED"]
    decided_by: UUID
    requested_by: UUID
    reason: str | None = None


class IpcCertified(_Payload):
    """Track T3's event: an IPC was certified. `net_certified` is the amount due this certificate as a
    decimal string in `currency` (shown as written, never recomputed)."""

    ipc_id: UUID
    project_id: UUID
    number: int
    certified_by: UUID
    net_certified: str
    currency: str


def _emit(uow: UnitOfWork, cmd: Command, topic: str, body: _Payload, project: UUID | None) -> None:
    uow.emit(
        Event(
            topic=topic,
            org_id=uow.caller.org_id,
            project_id=project,
            caused_by=cmd.client_command_id,
            payload=body.model_dump(mode="json"),
        )
    )


@dataclass(frozen=True, slots=True)
class Subject:
    """What a request is about: its kind, the request (or the package, for an award), its project (None
    for the company library) and a short label for the email."""

    kind: ApprovalKind
    request_id: UUID
    project_id: UUID | None
    label: str


def emit_requested(uow: UnitOfWork, cmd: Command, subject: Subject, permission: str) -> None:
    """Write approval.requested for the caller's request (in the command's transaction)."""
    assert uow.caller.user_id is not None
    body = ApprovalRequested(
        kind=subject.kind, request_id=subject.request_id, project_id=subject.project_id,
        subject=subject.label, permission=permission, requested_by=uow.caller.user_id,
    )  # fmt: skip
    _emit(uow, cmd, APPROVAL_REQUESTED, body, subject.project_id)


@dataclass(frozen=True, slots=True)
class Verdict:
    """A decision on a request: who asked, whether it was approved, and the reason given (if any)."""

    requested_by: UUID
    approved: bool
    reason: str | None = None


def emit_decided(uow: UnitOfWork, cmd: Command, subject: Subject, verdict: Verdict) -> None:
    """Write approval.decided for the caller's decision (in the command's transaction)."""
    assert uow.caller.user_id is not None
    body = ApprovalDecided(
        kind=subject.kind, request_id=subject.request_id, project_id=subject.project_id,
        subject=subject.label, state="APPROVED" if verdict.approved else "REJECTED",
        decided_by=uow.caller.user_id, requested_by=verdict.requested_by, reason=verdict.reason,
    )  # fmt: skip
    _emit(uow, cmd, APPROVAL_DECIDED, body, subject.project_id)
