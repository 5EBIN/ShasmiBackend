"""Wire models for the BOQ tree, item pricing, markups and the priced changes a command returns."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Amount, Factor, Qty, Rate, SignedPct, StrictModel, Value

__all__ = [
    "BillCreate",
    "Category",
    "ChangedItem",
    "ChangedNode",
    "Changes",
    "Markup",
    "MarkupChange",
    "MarkupCreate",
    "MarkupList",
    "MarkupPatch",
    "Node",
    "NodeChange",
    "NodeCreate",
    "NodeList",
    "NodeMove",
    "NodePatch",
    "PricingPatch",
    "QtyPatch",
    "RecalcCreate",
    "Tender",
    "UnallocatedLump",
]

Category = Literal["M", "L", "P", "S", "O"]
Ref = Annotated[str, Field(max_length=40)]
Desc = Annotated[str, Field(min_length=1, max_length=4000)]
Unit = Annotated[str, Field(max_length=20)]
Label = Annotated[str, Field(min_length=1, max_length=60)]
PricingMode = Literal["UNPRICED", "PLUG", "SPLIT_PLUG", "WORKSHEET", "PROVISIONAL", "RATE_ONLY", "INCLUDED"]


class BillCreate(StrictModel):
    """A new bill (a top-level node): after `after_id`, or first with `first`, else last."""

    description: Desc
    ref_code: Ref | None = None
    after_id: UUID | None = None
    first: bool = False


class NodeCreate(StrictModel):
    """A new level, sub-level, item or note under a bill or level: after `after_id`, first, or last."""

    node_type: Literal["LEVEL", "SUBLEVEL", "ITEM", "NOTE"]
    description: Desc
    ref_code: Ref | None = None
    unit: Unit | None = None
    qty: Qty | None = None
    after_id: UUID | None = None
    first: bool = False


class NodePatch(StrictModel):
    """Merge patch of a node's wording and status (boq.structure.edit)."""

    description: Desc | None = None
    ref_code: Ref | None = None
    unit: Unit | None = None
    status: Literal["ACTIVE", "OMITTED"] | None = None


class QtyPatch(StrictModel):
    """Merge patch of an item's quantity (boq.qty.edit); null clears it."""

    qty: Qty | None = None
    qty_source: Literal["CLIENT", "TAKEOFF", "MANUAL"] | None = None


class PricingPatch(StrictModel):
    """Merge patch of how an item is priced (boq.rate.edit). Null clears a field.

    `split_plug` replaces the item's split plug rates (one rate per category). A typed rate needs its
    basis; a provisional item needs `sum_kind` and `sum_amount`; a PS takes no addition.
    """

    pricing_mode: PricingMode | None = None
    plug_rate: Rate | None = None
    plug_category: Category | None = None
    lump_sum: Amount | None = None
    split_plug: dict[Category, Rate] | None = Field(default=None, max_length=5)
    rate_override: Rate | None = None
    rate_override_basis: Literal["NET", "GROSS"] | None = None
    sum_kind: Literal["PS", "PC", "DAYWORK"] | None = None
    sum_amount: Amount | None = None
    addition_pct: SignedPct | None = None
    ra_divisor: Factor | None = None


class NodeMove(StrictModel):
    """Move a node under `parent_id` (null = top level, bills only): after `after_id`, first, or last."""

    parent_id: UUID | None = None
    after_id: UUID | None = None
    first: bool = False


class Node(StrictModel):
    """A BOQ node. Net-cost fields are left out for callers without net-cost access."""

    id: UUID
    parent_id: UUID | None
    node_type: str
    sort_key: str
    ref_code: str | None
    description: str
    unit: str | None
    qty: Qty | None
    qty_source: str
    pricing_mode: str
    plug_rate: Rate | None = None
    plug_category: str
    lump_sum: Amount | None = None
    rate_override: Rate | None = None
    rate_override_basis: str | None = None
    sum_kind: str | None
    sum_amount: Amount | None
    addition_pct: SignedPct
    ra_divisor: Factor
    status: str
    version: int
    gross_unit_rate: Rate
    gross_total: Amount
    net_unit_rate: Rate | None = None
    net_total: Amount | None = None
    mlps_split: dict[str, Rate] | None = None
    split_plug: dict[str, Rate] | None = None


class NodeList(StrictModel):
    """A page of nodes in tree order (depth first, siblings by sort key)."""

    items: list[Node]
    next_cursor: str | None


class ChangedItem(StrictModel):
    """An item whose price moved."""

    id: UUID
    gross_unit_rate: Rate | None
    gross_total: Amount
    flags: list[str]
    net_unit_rate: Rate | None = None
    net_total: Amount | None = None
    buildup_rate: Rate | None = None
    lump_sum_variance: Amount | None = None


class ChangedNode(StrictModel):
    """A bill or level whose totals moved."""

    id: UUID
    gross_total: Amount
    net_total: Amount | None = None


class Tender(StrictModel):
    """The tender totals: the sum of the priced bills."""

    gross_total: Amount
    unpriced: int
    net_total: Amount | None = None


class UnallocatedLump(StrictModel):
    """A lump-sum markup with nothing in its scope to carry it (shown, not lost)."""

    rule_id: UUID
    amount: Value


class Changes(StrictModel):
    """What a command changed in the price. `refetch` is true when too many items moved to list."""

    items: list[ChangedItem]
    nodes: list[ChangedNode]
    tender: Tender
    refetch: bool
    unallocated_lumps: list[UnallocatedLump] | None = None


class NodeChange(StrictModel):
    """Response of a BOQ command: the node as it now is, the change log rev and the price changes."""

    rev: int
    node: Node | None
    changes: Changes


class MarkupCreate(StrictModel):
    """A markup rule. `scope_node_id` null = whole project; `category` null = all categories."""

    label: Label
    kind: Literal["PERCENT", "LUMP_SUM"]
    value: Value
    scope_node_id: UUID | None = None
    category: Category | None = None
    sort_order: Annotated[int, Field(ge=0, le=10_000)] = 0
    compound: bool = False


class MarkupPatch(StrictModel):
    """Merge patch of a markup rule."""

    label: Label | None = None
    value: Value | None = None
    category: Category | None = None
    sort_order: Annotated[int, Field(ge=0, le=10_000)] | None = None
    compound: bool | None = None


class Markup(StrictModel):
    """A markup rule."""

    id: UUID
    label: str
    kind: str
    value: Value
    scope_node_id: UUID | None
    category: str | None
    sort_order: int
    compound: bool
    version: int


class MarkupList(StrictModel):
    """A project's markup schedule (tens of rules, so not paged)."""

    rules: list[Markup]


class MarkupChange(StrictModel):
    """Response of a markup command: the rule as it now is (null once removed) and the price changes."""

    rev: int
    rule: Markup | None
    changes: Changes


class RecalcCreate(StrictModel):
    """Recalculate every derived figure as a job: the whole project (no bill_ids), or the bills named."""

    bill_ids: Annotated[list[UUID], Field(max_length=200)] = Field(default_factory=list)
    reason: Literal["MANUAL", "RATES_CHANGED", "ROUNDING_CHANGED", "IMPORT"] = "MANUAL"
