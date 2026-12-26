"""Wire models for track T10 (core depth): price codes, bill pagination, crews, hour totals, cost codes.

A price code is one stored rate many items take; changing it reprices them all through the bus. A crew
has an output per hour or day, so labour and plant hours and durations come out of a build-up.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Qty, Rate, StrictModel

__all__ = [
    "CostCode",
    "CostCodeCreate",
    "CostCodeLink",
    "CostCodeLinks",
    "CostCodeList",
    "Crew",
    "CrewCreate",
    "CrewList",
    "CrewMember",
    "CrewPatch",
    "HourRow",
    "HourTotals",
    "ItemPriceCode",
    "PriceCode",
    "PriceCodeChange",
    "PriceCodeCreate",
    "PriceCodeList",
    "PriceCodePatch",
    "PrintLayout",
]

Code = Annotated[str, Field(min_length=1, max_length=40)]


class PriceCodeCreate(StrictModel):
    """A stored rate items can take."""

    code: Code
    description: Annotated[str, Field(min_length=1, max_length=500)]
    unit: Annotated[str, Field(max_length=20)] | None = None
    rate: Rate


class PriceCodePatch(StrictModel):
    """Change a price code; a new rate reprices every item on it."""

    description: Annotated[str, Field(min_length=1, max_length=500)] | None = None
    unit: Annotated[str, Field(max_length=20)] | None = None
    rate: Rate | None = None


class PriceCode(PriceCodeCreate):
    """A price code and how many items use it."""

    id: UUID
    item_count: int
    version: int


class PriceCodeList(StrictModel):
    """A page of price codes."""

    items: list[PriceCode]
    next_cursor: str | None


class PriceCodeChange(StrictModel):
    """Response of a price code command: the rev, the code and how many items were repriced."""

    rev: int
    price_code: PriceCode
    repriced_items: int


class ItemPriceCode(StrictModel):
    """Put an item on a price code, or take it off (null)."""

    price_code_id: UUID | None


class PrintLayout(StrictModel):
    """Bill pagination for prints: page breaks before these nodes, page totals, collections, summary."""

    page_breaks: Annotated[list[UUID], Field(max_length=5000)] = Field(default_factory=list)
    page_totals: bool = False
    collection_pages: bool = False
    summary_page: bool = False
    rows_per_page: Annotated[int, Field(ge=10, le=200)] | None = None


class CrewMember(StrictModel):
    """A labour or plant resource in a crew and how many of it."""

    resource_id: UUID
    count: Qty


class CrewCreate(StrictModel):
    """A crew and its output (e.g. 12 m3 per hour)."""

    code: Code
    name: Annotated[str, Field(min_length=1, max_length=120)]
    output_qty: Qty
    output_unit: Annotated[str, Field(min_length=1, max_length=20)]
    per: Literal["HOUR", "DAY"]
    members: Annotated[list[CrewMember], Field(max_length=100)] = Field(default_factory=list)


class CrewPatch(StrictModel):
    """Change a crew; build-ups using it recompute their hours."""

    name: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    output_qty: Qty | None = None
    output_unit: Annotated[str, Field(min_length=1, max_length=20)] | None = None
    per: Literal["HOUR", "DAY"] | None = None
    members: Annotated[list[CrewMember], Field(max_length=100)] = Field(default_factory=list)


class Crew(CrewCreate):
    """A crew."""

    id: UUID
    version: int


class CrewList(StrictModel):
    """A page of crews."""

    items: list[Crew]
    next_cursor: str | None


class HourRow(StrictModel):
    """Labour and plant hours, and the duration, of one item (or a resource across the project)."""

    node_id: UUID | None = None
    resource_id: UUID | None = None
    labour_hours: Qty
    plant_hours: Qty
    duration_days: Qty | None = None


class HourTotals(StrictModel):
    """Hour totals for the resource summary."""

    labour_hours: Qty
    plant_hours: Qty
    rows: list[HourRow]
    next_cursor: str | None


class CostCodeCreate(StrictModel):
    """A company cost code (seam)."""

    scheme: Literal["ACTIVITY", "PHASE", "DISCIPLINE", "OTHER"]
    code: Code
    name: Annotated[str, Field(min_length=1, max_length=120)]
    parent_id: UUID | None = None


class CostCode(CostCodeCreate):
    """A cost code."""

    id: UUID
    version: int


class CostCodeList(StrictModel):
    """A page of cost codes."""

    items: list[CostCode]
    next_cursor: str | None


class CostCodeLink(StrictModel):
    """A cost code on one BOQ item or one resource."""

    cost_code_id: UUID
    node_id: UUID | None = None
    resource_id: UUID | None = None


class CostCodeLinks(StrictModel):
    """Replace the project's cost code links."""

    links: Annotated[list[CostCodeLink], Field(max_length=20000)]
