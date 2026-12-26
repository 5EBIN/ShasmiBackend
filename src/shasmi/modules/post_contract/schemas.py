"""Wire models for the contract after award (track T3): rules, variations, contract sums, IPCs and seams.

ContractRules holds every value that is a commercial decision (retention, advance recovery, profit on
variations, indexation, claim notice periods). Each is null until the company sets a default or the
contract sets its own: nothing here assumes a standard form. The company defaults are copied into a
contract when it is frozen, and the contract's values are then edited per contract.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Amount, Factor, Pct, Qty, Rate, Ratio, StrictModel

__all__ = [
    "Claim",
    "ClaimCreate",
    "ClaimList",
    "ClaimPatch",
    "Contract",
    "ContractChange",
    "ContractFreeze",
    "ContractPatch",
    "ContractRules",
    "ContractSum",
    "ContractSumList",
    "IndexLine",
    "IndexSchedule",
    "Ipc",
    "IpcChange",
    "IpcCreate",
    "IpcList",
    "IpcTotals",
    "MaterialOnSite",
    "MaterialsIn",
    "Milestone",
    "Milestones",
    "SubCertificate",
    "SubCertificateCreate",
    "SubCertificateList",
    "SumEntry",
    "SumEntryCreate",
    "Valuation",
    "ValuationLine",
    "Valuations",
    "Variation",
    "VariationChange",
    "VariationCreate",
    "VariationList",
    "VariationPatch",
]

Text = Annotated[str, Field(min_length=1, max_length=500)]
Days = Annotated[int, Field(ge=1, le=3650)]


class ContractRules(StrictModel):
    """IPC and contract rules. Null means not set; T3 refuses to certify while a rule it needs is unset."""

    retention_pct: Pct | None = None
    retention_cap_pct: Pct | None = None
    retention_release_at_taking_over_pct: Pct | None = None
    advance_recovery_pct: Pct | None = None
    advance_recovery_start_pct: Pct | None = None
    payment_days: Annotated[int, Field(ge=0, le=365)] | None = None
    min_ipc_amount: Amount | None = None
    variation_profit_pct: Pct | None = None
    indexation_enabled: bool | None = None
    claim_notice_days: Days | None = None
    claim_full_days: Days | None = None


class ContractFreeze(StrictModel):
    """Freeze the awarded tender revision as the contract BOQ (contract.lock, a CRITICAL key)."""

    revision_id: UUID
    contract_sum: Amount
    advance_amount: Amount | None = None
    vat_pct: Pct | None = None
    rules: ContractRules | None = None


class ContractPatch(StrictModel):
    """Change the contract's own rules (contract.edit). The frozen BOQ itself never changes. The taking-over
    date releases the first part of retention and the end of the defects period the rest (FIDIC 14.9)."""

    advance_amount: Amount | None = None
    vat_pct: Pct | None = None
    rules: ContractRules | None = None
    taking_over_on: date | None = None
    defects_expiry_on: date | None = None


class Milestone(StrictModel):
    """A milestone for progress by milestone; weights of one item's milestones add up to 100."""

    id: UUID | None = None
    boq_item_id: UUID | None = None
    name: Annotated[str, Field(min_length=1, max_length=120)]
    weight_pct: Pct
    due_date: date | None = None


class Milestones(StrictModel):
    """Replace the milestone plan."""

    items: Annotated[list[Milestone], Field(max_length=2000)]


class Contract(StrictModel):
    """The frozen contract: its baseline, sum, rules and milestone plan."""

    project_id: UUID
    baseline_snapshot_id: UUID
    contract_sum: Amount
    advance_amount: Amount | None = None
    vat_pct: Pct | None = None
    rules: ContractRules
    milestones: list[Milestone]
    taking_over_on: date | None = None
    defects_expiry_on: date | None = None
    frozen_at: datetime
    frozen_by: UUID
    version: int


class ContractChange(StrictModel):
    """Response of a contract command: the change log rev and the contract."""

    rev: int
    contract: Contract


class VariationCreate(StrictModel):
    """Raise a variation, by instruction or by a request for proposal."""

    vo_no: Annotated[str, Field(min_length=1, max_length=20)]
    title: Annotated[str, Field(min_length=1, max_length=200)]
    origin: Literal["INSTRUCTION", "PROPOSAL"]
    instruction_ref: Annotated[str, Field(max_length=60)] | None = None
    item_ids: Annotated[list[UUID], Field(max_length=2000)] = Field(default_factory=list)
    claimed_amount: Amount | None = None
    time_impact_days: Annotated[int, Field(ge=0, le=3650)] | None = None
    rate_basis: Literal["INTERNAL", "EXTERNAL"] | None = None
    profit_pct: Pct | None = None


class VariationPatch(StrictModel):
    """Change a variation before it is decided (price, time, status, profit override)."""

    title: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    status: Literal["NOTIFIED", "PROPOSAL_REQUESTED", "PENDING", "SUBMITTED", "WITHDRAWN"] | None = None
    item_ids: Annotated[list[UUID], Field(max_length=2000)] = Field(default_factory=list)
    claimed_amount: Amount | None = None
    time_impact_days: Annotated[int, Field(ge=0, le=3650)] | None = None
    rate_basis: Literal["INTERNAL", "EXTERNAL"] | None = None
    profit_pct: Pct | None = None


class Variation(StrictModel):
    """A variation with its price, time impact and status."""

    id: UUID
    vo_no: str
    title: str
    origin: Literal["INSTRUCTION", "PROPOSAL"] | None = None
    instruction_ref: str | None = None
    status: Literal[
        "NOTIFIED", "PROPOSAL_REQUESTED", "PENDING", "SUBMITTED", "APPROVED", "REJECTED", "WITHDRAWN"
    ]
    item_ids: list[UUID]
    claimed_amount: Amount | None = None
    approved_amount: Amount | None = None
    time_impact_days: int | None = None
    rate_basis: Literal["INTERNAL", "EXTERNAL"] | None = None
    profit_pct: Pct | None = None
    created_at: datetime
    version: int


class VariationList(StrictModel):
    """A page of variations."""

    items: list[Variation]
    next_cursor: str | None


class VariationChange(StrictModel):
    """Response of a variation command."""

    rev: int
    variation: Variation


class ContractSum(StrictModel):
    """A provisional sum, prime cost sum or dayworks schedule and what has been spent against it."""

    id: UUID
    kind: Literal["PROVISIONAL", "PRIME_COST", "DAYWORK"]
    boq_item_id: UUID | None = None
    description: str
    budget_amount: Amount
    spent_amount: Amount
    version: int


class ContractSumList(StrictModel):
    """Every contract sum of the contract."""

    items: list[ContractSum]
    next_cursor: str | None


class SumEntryCreate(StrictModel):
    """Spend against a contract sum: a daywork sheet or an instructed provisional sum."""

    entry_date: date
    description: Text
    amount: Amount
    period_id: UUID | None = None
    evidence_ids: Annotated[list[UUID], Field(max_length=50)] = Field(default_factory=list)


class SumEntry(SumEntryCreate):
    """A recorded entry."""

    id: UUID
    sum_id: UUID
    created_at: datetime


class IpcCreate(StrictModel):
    """Open the next IPC period with its cut-off date."""

    cutoff_date: date
    cap_amount: Amount | None = None


class ValuationLine(StrictModel):
    """One line of a valuation: by quantity, percent complete or milestone, ours beside theirs."""

    boq_item_id: UUID | None = None
    variation_id: UUID | None = None
    milestone_id: UUID | None = None
    basis: Literal["QTY", "PERCENT", "MILESTONE"]
    internal_qty: Qty | None = None
    external_qty: Qty | None = None
    pct_complete: Pct | None = None


class Valuations(StrictModel):
    """Replace an IPC's valuation lines."""

    lines: Annotated[list[ValuationLine], Field(max_length=20000)]


class MaterialOnSite(StrictModel):
    """Materials delivered but not yet built in."""

    resource_id: UUID | None = None
    description: Text
    qty: Qty
    rate: Rate
    evidence_ids: Annotated[list[UUID], Field(max_length=50)] = Field(default_factory=list)


class MaterialsIn(StrictModel):
    """Replace an IPC's materials on site."""

    items: Annotated[list[MaterialOnSite], Field(max_length=2000)]


class IpcTotals(StrictModel):
    """An IPC's cumulative and this-period amounts, each deduction shown."""

    gross_to_date: Amount
    previous_certified: Amount
    measured_work: Amount
    variations: Amount
    contract_sums: Amount
    materials_on_site: Amount
    price_adjustment: Amount | None = None
    retention: Amount
    retention_released: Amount
    advance_recovered: Amount
    net_this_period: Amount
    vat: Amount | None = None
    due_this_period: Amount


class Valuation(ValuationLine):
    """A valuation line with its amount."""

    id: UUID
    amount: Amount | None = None
    version: int


class Ipc(StrictModel):
    """An IPC: its period, status, valuation lines, materials and totals."""

    id: UUID
    period_no: int
    cutoff_date: date
    status: Literal["DRAFT", "SUBMITTED", "CERTIFIED", "PAID"]
    cap_amount: Amount | None = None
    due_date: date | None = None
    prepared_by: UUID | None = None
    certified_by: UUID | None = None
    certified_at: datetime | None = None
    lines: list[Valuation]
    materials: list[MaterialOnSite]
    totals: IpcTotals | None = None
    version: int


class IpcList(StrictModel):
    """IPCs, newest first (lines left out)."""

    items: list[Ipc]
    next_cursor: str | None


class IpcChange(StrictModel):
    """Response of an IPC command."""

    rev: int
    ipc: Ipc


class IndexLine(StrictModel):
    """One cost index in the price adjustment formula, with its weighting and base value."""

    index_code: Annotated[str, Field(min_length=1, max_length=40)]
    description: Annotated[str, Field(min_length=1, max_length=200)]
    weight: Ratio
    base_value: Factor
    source: Annotated[str, Field(max_length=200)] | None = None
    values: Annotated[dict[str, Factor], Field(max_length=600)] = Field(default_factory=dict)


class IndexSchedule(StrictModel):
    """The contract's price adjustment schedule (seam): the fixed part and the indices. `values` maps a
    month (YYYY-MM) to the published index value."""

    fixed_part: Ratio | None = None
    lines: Annotated[list[IndexLine], Field(max_length=50)]


class SubCertificateCreate(StrictModel):
    """Open a payment certificate to a subcontractor (seam)."""

    period_no: Annotated[int, Field(ge=1)]
    cutoff_date: date
    gross_amount: Amount | None = None


class SubCertificate(SubCertificateCreate):
    """A subcontractor payment certificate."""

    id: UUID
    commitment_id: UUID
    status: Literal["DRAFT", "SUBMITTED", "CERTIFIED", "PAID"]
    certified_by: UUID | None = None
    certified_at: datetime | None = None
    version: int


class SubCertificateList(StrictModel):
    """A commitment's certificates."""

    items: list[SubCertificate]
    next_cursor: str | None


class ClaimCreate(StrictModel):
    """Log a claim event (seam); the notice and full-claim dates come from the contract's rules."""

    ref: Annotated[str, Field(min_length=1, max_length=40)]
    title: Annotated[str, Field(min_length=1, max_length=200)]
    event_date: date
    aware_date: date
    amount_claimed: Amount | None = None
    days_claimed: Annotated[int, Field(ge=0, le=3650)] | None = None


class ClaimPatch(StrictModel):
    """Record notice, submission or outcome."""

    notified_on: date | None = None
    submitted_on: date | None = None
    status: Literal["OPEN", "NOTIFIED", "SUBMITTED", "AGREED", "REJECTED", "WITHDRAWN"] | None = None
    amount_claimed: Amount | None = None
    days_claimed: Annotated[int, Field(ge=0, le=3650)] | None = None


class Claim(StrictModel):
    """A claim with its deadlines (null while the contract has no notice periods set)."""

    id: UUID
    ref: str
    title: str
    event_date: date
    aware_date: date
    notice_due_on: date | None = None
    full_due_on: date | None = None
    notified_on: date | None = None
    submitted_on: date | None = None
    status: Literal["OPEN", "NOTIFIED", "SUBMITTED", "AGREED", "REJECTED", "WITHDRAWN"]
    amount_claimed: Amount | None = None
    days_claimed: int | None = None
    version: int


class ClaimList(StrictModel):
    """A page of claims, nearest deadline first."""

    items: list[Claim]
    next_cursor: str | None
