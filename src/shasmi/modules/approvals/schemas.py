"""Wire models for approval requests and the estimate (tender) lock."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Amount, StrictModel
from shasmi.modules.projects.schemas import Project

__all__ = [
    "Approval",
    "ApprovalChange",
    "ApprovalList",
    "ApprovalRequested",
    "Decide",
    "LockChange",
    "Reason",
]

Why = Annotated[str, Field(min_length=3, max_length=500)]


class Approval(StrictModel):
    """One approval request. `subject_amount` is the gross tender total the approver saw."""

    id: UUID
    subject_type: Literal["RATE_PROMOTION", "ESTIMATE_LOCK", "TENDER_PRICE", "AWARD", "VARIATION", "IPC"]
    subject_id: UUID
    subject_amount: Amount | None = None
    required_permission: str
    state: Literal["DRAFT", "SUBMITTED", "APPROVED", "REJECTED", "STALE"]
    requested_by: UUID
    requested_at: datetime
    decided_by: UUID | None = None
    decided_at: datetime | None = None
    reason: str | None = None
    self_approved: bool
    version: int


class ApprovalList(StrictModel):
    items: Annotated[list[Approval], Field(max_length=200)]
    next_cursor: str | None = None


class Decide(StrictModel):
    """Approve. `self_approve` with a reason is needed when you changed the estimate yourself and the
    org allows self-approval (SELF_APPROVE mode); a STRICT org needs a second person."""

    self_approve: bool = False
    reason: Why | None = None


class Reason(StrictModel):
    reason: Why


class ApprovalRequested(StrictModel):
    approval: Approval


class ApprovalChange(StrictModel):
    approval: Approval
    project: Project


class LockChange(StrictModel):
    rev: int
    project: Project
