"""Wire models for track T1: alternative estimates inside one tender, and the deep revision compare.

An option is a whole alternative estimate (another structure, another method) priced from its own
snapshot. The compare goes past BOQ lines into rate build-ups and resources, and explains the change in
the tender total as the sum of its parts, so it reconciles to the last decimal. Net cost and margin in
a compare are left out for a caller without cost.net.read / margin.read, as everywhere.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Amount, Qty, Rate, StrictModel

__all__ = [
    "CompareExport",
    "CompareLine",
    "CompareQuery",
    "CompareReport",
    "Option",
    "OptionChange",
    "OptionCreate",
    "OptionList",
    "OptionPatch",
]

CompareScope = Literal["BOQ", "BUILDUPS", "RESOURCES"]


class OptionCreate(StrictModel):
    """Start an alternative estimate, copied from a revision (or the live BOQ when none is given)."""

    name: Annotated[str, Field(min_length=1, max_length=80)]
    from_revision_id: UUID | None = None
    note: Annotated[str, Field(max_length=2000)] | None = None


class OptionPatch(StrictModel):
    """Rename, note, select as the tendered option, or discard."""

    name: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    note: Annotated[str, Field(max_length=2000)] | None = None
    status: Literal["DRAFT", "SELECTED", "DISCARDED"] | None = None


class Option(StrictModel):
    """An alternative estimate and its totals."""

    id: UUID
    option_no: int
    name: str
    status: Literal["DRAFT", "SELECTED", "DISCARDED"]
    snapshot_id: UUID | None = None
    gross_total: Amount | None = None
    net_total: Amount | None = None
    note: str | None = None
    created_at: datetime
    version: int


class OptionList(StrictModel):
    """Every option of the tender, by number."""

    items: list[Option]
    next_cursor: str | None


class OptionChange(StrictModel):
    """Response of an option command."""

    rev: int
    option: Option


class CompareQuery(StrictModel):
    """What to compare a revision with, at what depth, and which page."""

    against: UUID = Field(description="The revision or option to compare with")
    scope: CompareScope = "BOQ"
    limit: Annotated[int, Field(ge=1, le=200)] = 200
    cursor: Annotated[str, Field(max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")] | None = None


class CompareLine(StrictModel):
    """One difference: a BOQ item, a build-up line or a resource, and its effect on the total."""

    scope: CompareScope
    key: str
    node_id: UUID | None = None
    resource_id: UUID | None = None
    change: Literal["ADDED", "REMOVED", "CHANGED"]
    fields: list[str]
    old_qty: Qty | None = None
    new_qty: Qty | None = None
    old_rate: Rate | None = None
    new_rate: Rate | None = None
    effect: Amount | None = None


class CompareReport(StrictModel):
    """Two revisions or options compared: the lines that differ and the totals change explained."""

    base: UUID
    against: UUID
    scope: CompareScope
    base_total: Amount
    against_total: Amount
    by_cause: dict[str, Amount]
    items: list[CompareLine]
    next_cursor: str | None


class CompareExport(StrictModel):
    """Queue the variance report as a file (xlsx, CSV or PDF)."""

    against: UUID
    scope: CompareScope = "BOQ"
    format: Literal["xlsx", "csv", "pdf"]
