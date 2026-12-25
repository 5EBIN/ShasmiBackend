"""Wire models for tender revisions: a frozen snapshot of the BOQ and the line deltas between two."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Amount, Qty, Rate, StrictModel

__all__ = ["Delta", "DeltaList", "Revision", "RevisionChange", "RevisionCreate", "RevisionList"]


class RevisionCreate(StrictModel):
    """Freeze the BOQ as it is now under a label ('Rev 1', 'Addendum 2')."""

    label: Annotated[str, Field(min_length=1, max_length=60)]
    note: Annotated[str, Field(max_length=2000)] | None = None


class Revision(StrictModel):
    """A revision: its snapshot, status and the tender totals frozen with it."""

    id: UUID
    label: str
    status: Literal["REVIEWING", "APPLIED", "DISCARDED"]
    snapshot_id: UUID
    created_at: datetime
    gross_total: Amount
    net_total: Amount | None = None
    note: str | None = None


class RevisionList(StrictModel):
    """A page of revisions, newest first."""

    items: list[Revision]
    next_cursor: str | None


class RevisionChange(StrictModel):
    """Response of a revision command: the change log rev and the revision."""

    rev: int
    revision: Revision


class Delta(StrictModel):
    """One item's difference between two revisions (ADDED, REMOVED or CHANGED fields)."""

    node_id: UUID
    ref: str | None
    change: Literal["ADDED", "REMOVED", "CHANGED"]
    fields: list[str]
    old_qty: Qty | None = None
    new_qty: Qty | None = None
    old_gross_unit_rate: Rate | None = None
    new_gross_unit_rate: Rate | None = None
    old_gross_total: Amount | None = None
    new_gross_total: Amount | None = None


class DeltaList(StrictModel):
    """A page of deltas against another revision, in tree order."""

    against: UUID
    items: list[Delta]
    next_cursor: str | None
