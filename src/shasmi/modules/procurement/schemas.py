"""Wire models for bid leveling (track T2): packages, quotes, the levelled grid, awards, the directory.

Quoted rates and amounts are cost side: reading quotes or the levelled grid needs cost.net.read.
Every amount stays in its quote's currency; the grid also shows it normalised (currency and discount)
into the package currency, with the rate and discount used.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Amount, Factor, Pct, Qty, Rate, StrictModel

__all__ = [
    "Alternate",
    "AlternateCreate",
    "Award",
    "AwardCreate",
    "BidSubmit",
    "Commitment",
    "CommitmentList",
    "Invitation",
    "InvitationCreate",
    "InvitationList",
    "LevelCell",
    "LevelRow",
    "Leveling",
    "Package",
    "PackageCreate",
    "PackageItems",
    "PackageList",
    "PackagePatch",
    "Qualification",
    "Quote",
    "QuoteCreate",
    "QuoteLine",
    "QuoteLineIn",
    "QuoteLinePatch",
    "QuoteList",
    "QuotePatch",
    "SoftAward",
    "Vendor",
    "VendorCreate",
    "VendorList",
    "VendorPatch",
]

Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Text = Annotated[str, Field(min_length=1, max_length=500)]
Scope = Literal["INCLUDED", "EXCLUDED", "NOT_STATED", "ALLOWANCE", "ALTERNATE", "QUALIFIED"]
PackageStatus = Literal["DRAFT", "SENT", "LEVELING", "SOFT_AWARDED", "AWARDED"]


class AlternateCreate(StrictModel):
    """An alternate priced beside the base bid ('ALT-1 precast stairs')."""

    code: Annotated[str, Field(min_length=1, max_length=20)]
    description: Text


class Alternate(AlternateCreate):
    """A package alternate."""

    id: UUID
    version: int


class PackageCreate(StrictModel):
    """A package of BOQ lines sent out for subcontract (S) or material (M) quotes."""

    name: Annotated[str, Field(min_length=1, max_length=120)]
    category: Literal["S", "M"]
    currency: Currency | None = None
    due_date: date | None = None
    item_ids: Annotated[list[UUID], Field(max_length=5000)] = Field(default_factory=list)


class PackagePatch(StrictModel):
    """Change a package's name, currency, due date or status."""

    name: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    currency: Currency | None = None
    due_date: date | None = None
    status: Literal["DRAFT", "SENT", "LEVELING"] | None = None


class PackageItems(StrictModel):
    """Replace the BOQ items (and resources, for material packages) in a package."""

    item_ids: Annotated[list[UUID], Field(max_length=5000)] = Field(default_factory=list)
    resource_ids: Annotated[list[UUID], Field(max_length=5000)] = Field(default_factory=list)


class Package(StrictModel):
    """A package, its alternates and how many quotes it has."""

    id: UUID
    name: str
    category: Literal["S", "M"]
    status: PackageStatus
    currency: str | None = None
    due_date: date | None = None
    item_count: int
    quote_count: int
    alternates: list[Alternate]
    version: int


class PackageList(StrictModel):
    """A page of packages."""

    items: list[Package]
    next_cursor: str | None


class Qualification(StrictModel):
    """An inclusion, exclusion, assumption or commercial term the bidder stated."""

    kind: Literal["EXCLUSION", "INCLUSION", "ASSUMPTION", "COMMERCIAL"]
    text: Annotated[str, Field(min_length=1, max_length=2000)]
    cost_impact: Amount | None = None


class QuoteLineIn(StrictModel):
    """One quoted line as the bidder wrote it, optionally mapped to a BOQ item or alternate."""

    boq_item_id: UUID | None = None
    resource_id: UUID | None = None
    alternate_id: UUID | None = None
    vendor_ref: Annotated[str, Field(max_length=40)] | None = None
    vendor_desc: Annotated[str, Field(max_length=2000)] | None = None
    vendor_unit: Annotated[str, Field(max_length=20)] | None = None
    vendor_qty: Qty | None = None
    quoted_rate: Rate | None = None
    lump_sum_amount: Amount | None = None
    scope_state: Scope = "NOT_STATED"


class QuoteCreate(StrictModel):
    """A quote received from a vendor in the directory."""

    vendor_id: UUID
    received_at: date | None = None
    valid_until: date | None = None
    currency: Currency
    fx_rate: Factor | None = None
    discount_pct: Pct | None = None
    payment_terms: Annotated[str, Field(max_length=500)] | None = None
    lead_time_days: Annotated[int, Field(ge=0, le=3650)] | None = None
    lines: Annotated[list[QuoteLineIn], Field(max_length=5000)] = Field(default_factory=list)
    qualifications: Annotated[list[Qualification], Field(max_length=200)] = Field(default_factory=list)


class QuotePatch(StrictModel):
    """Normalise a quote: its currency rate into the package currency, discount and validity."""

    fx_rate: Factor | None = None
    discount_pct: Pct | None = None
    valid_until: date | None = None
    status: Literal["RECEIVED", "NORMALISED", "REJECTED"] | None = None
    qualifications: Annotated[list[Qualification], Field(max_length=200)] = Field(default_factory=list)


class QuoteLinePatch(StrictModel):
    """Map a quoted line, set its scope, or fill a missing price with a plug."""

    boq_item_id: UUID | None = None
    alternate_id: UUID | None = None
    scope_state: Scope | None = None
    match_status: Literal["SUGGESTED", "CONFIRMED", "UNMATCHED"] | None = None
    plug_source: Literal["OWN_RATE", "OTHER_BIDDER"] | None = None
    plug_quote_id: UUID | None = None
    gap_allowance: Amount | None = None


class QuoteLine(QuoteLineIn):
    """A quoted line with its match and any plug that fills it."""

    id: UUID
    match_status: Literal["SUGGESTED", "CONFIRMED", "UNMATCHED"]
    plug_source: Literal["OWN_RATE", "OTHER_BIDDER"] | None = None
    plug_quote_id: UUID | None = None
    gap_allowance: Amount | None = None
    version: int


class Quote(StrictModel):
    """A quote, its lines and qualifications."""

    id: UUID
    package_id: UUID
    vendor_id: UUID
    vendor_name: str
    revision: int
    status: Literal["RECEIVED", "NORMALISED", "AWARDED", "REJECTED"]
    currency: str
    fx_rate: Factor | None = None
    discount_pct: Pct | None = None
    received_at: date | None = None
    valid_until: date | None = None
    lines: list[QuoteLine]
    qualifications: list[Qualification]
    version: int


class QuoteList(StrictModel):
    """A package's quotes (lines left out; read one quote for them)."""

    items: list[Quote]
    next_cursor: str | None


class LevelCell(StrictModel):
    """One bidder's price for one row, normalised into the package currency."""

    quote_id: UUID
    rate: Rate | None = None
    amount: Amount | None = None
    scope_state: Scope
    plugged: bool
    flags: list[Literal["MISSING", "EXCLUDED", "QUALIFIED", "OUTLIER", "ALTERNATE"]]


class LevelRow(StrictModel):
    """One BOQ item (or alternate) across every bidder, with our own rate beside them."""

    boq_item_id: UUID | None = None
    resource_id: UUID | None = None
    alternate_id: UUID | None = None
    ref: str | None = None
    description: str
    unit: str | None = None
    qty: Qty | None = None
    own_rate: Rate | None = None
    cells: list[LevelCell]


class Leveling(StrictModel):
    """The levelled grid: every row, and each bidder's normalised total with plugs and adjustments."""

    package_id: UUID
    currency: str | None = None
    rows: list[LevelRow]
    totals: dict[str, Amount]
    plug_totals: dict[str, Amount]
    qualification_totals: dict[str, Amount]
    missing: dict[str, int] = Field(default_factory=dict)  # rows each bidder neither priced nor had plugged


class SoftAward(StrictModel):
    """Recommend a bidder before the final award (the award.recommend half of the pair)."""

    quote_id: UUID
    alternate_ids: Annotated[list[UUID], Field(max_length=50)] = Field(default_factory=list)
    note: Annotated[str, Field(max_length=2000)] | None = None


class AwardCreate(StrictModel):
    """Award the package (or some items) to a quote, making a subcontract or purchase order."""

    quote_id: UUID
    kind: Literal["SUBCONTRACT", "PURCHASE_ORDER"]
    commitment_ref: Annotated[str, Field(min_length=1, max_length=40)]
    item_ids: Annotated[list[UUID], Field(max_length=5000)] = Field(default_factory=list)
    alternate_ids: Annotated[list[UUID], Field(max_length=50)] = Field(default_factory=list)
    push_rates: bool = True
    self_approve: bool = False  # the recommender awarding: only in an org in SELF_APPROVE mode, with a reason
    reason: Annotated[str, Field(min_length=1, max_length=2000)] | None = None


class Award(StrictModel):
    """Response of an award: the change log rev, the award and the commitment it made."""

    rev: int
    award_id: UUID
    kind: Literal["SOFT", "FINAL"]
    commitment_id: UUID | None = None
    repriced_items: int


class Commitment(StrictModel):
    """A subcontract or purchase order made by an award."""

    id: UUID
    kind: Literal["SUBCONTRACT", "PURCHASE_ORDER"]
    ref: str
    package_id: UUID
    vendor_id: UUID
    currency: str
    amount: Amount
    status: Literal["DRAFT", "ISSUED", "CLOSED", "CANCELLED"]
    created_at: datetime
    version: int


class CommitmentList(StrictModel):
    """A page of commitments."""

    items: list[Commitment]
    next_cursor: str | None


class VendorCreate(StrictModel):
    """A subcontractor or supplier in the company directory."""

    name: Annotated[str, Field(min_length=1, max_length=200)]
    kind: Literal["SUBCONTRACTOR", "SUPPLIER", "BOTH"]
    trades: Annotated[list[Annotated[str, Field(max_length=60)]], Field(max_length=30)] = Field(
        default_factory=list
    )
    contact_name: Annotated[str, Field(max_length=120)] | None = None
    contact_email: Annotated[str, Field(max_length=254)] | None = None
    contact_phone: Annotated[str, Field(max_length=40)] | None = None


class VendorPatch(StrictModel):
    """Change a directory entry (or mark it inactive)."""

    name: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    kind: Literal["SUBCONTRACTOR", "SUPPLIER", "BOTH"] | None = None
    trades: Annotated[list[Annotated[str, Field(max_length=60)]], Field(max_length=30)] = Field(
        default_factory=list
    )
    contact_name: Annotated[str, Field(max_length=120)] | None = None
    contact_email: Annotated[str, Field(max_length=254)] | None = None
    contact_phone: Annotated[str, Field(max_length=40)] | None = None
    active: bool | None = None


class Vendor(StrictModel):
    """A directory entry."""

    id: UUID
    name: str
    kind: Literal["SUBCONTRACTOR", "SUPPLIER", "BOTH"]
    trades: list[str]
    contact_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    active: bool
    version: int


class VendorList(StrictModel):
    """A page of the directory."""

    items: list[Vendor]
    next_cursor: str | None


class InvitationCreate(StrictModel):
    """Invite directory vendors to bid on a package through the outside bidder portal (seam)."""

    vendor_ids: Annotated[list[UUID], Field(min_length=1, max_length=50)]
    expires_on: date


class Invitation(StrictModel):
    """One portal invitation (the link token is sent once and never stored)."""

    id: UUID
    vendor_id: UUID
    status: Literal["INVITED", "OPENED", "SUBMITTED", "DECLINED", "WITHDRAWN"]
    expires_at: datetime


class InvitationList(StrictModel):
    """The invitations made."""

    items: list[Invitation]


class BidSubmit(StrictModel):
    """A bidder's own quote through the portal (seam): lines against the package's items."""

    currency: Currency
    valid_until: date | None = None
    lines: Annotated[list[QuoteLineIn], Field(max_length=5000)]
    qualifications: Annotated[list[Qualification], Field(max_length=200)] = Field(default_factory=list)
