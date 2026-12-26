"""Interim payment certificate maths (Sprint 3 T3): pure Decimal, no database, so the cash flow track (T9)
can run the same rules on forecast progress.

Every amount is cumulative to the IPC's cut-off and the period amount is that less the previous
certificate (FIDIC 2017 14.3: the Statement shows the value of work executed up to the end of the
period). Deductions are negative so the certificate column adds up. Rules follow FIDIC 2017:

- Retention (14.3(iii)): the retention % of the work executed plus price adjustment, never of materials
  on site, until the retention limit (cap % x contract sum). Half (the release %) is certified back at
  taking-over and the rest once the defects period has expired (14.9).
- Advance repayment (14.2.3): starts in the IPC where the gross to date (advance and retention left out)
  passes the start % of the contract sum, at the recovery % of each IPC's gross, until repaid.
- Price adjustment (13.7): (a + sum of b x Ln/Lo - 1) x the measured work of the period, with each index
  for the month 49 days before the cut-off. Off unless the contract switches indexation on.
- Minimum IPC amount (14.6): a certificate below it is not issued.

Each line is rounded to the project's amount places as it is valued; the cumulative figures are rounded
once, so every certificate reconciles: period = to date - previous, to the last decimal.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from shasmi.core.money import engine_context, quantize
from shasmi.engine.rounding import RoundingPolicy

__all__ = [
    "INDEX_LAG_DAYS",
    "Index",
    "Previous",
    "Progress",
    "Terms",
    "Totals",
    "compute",
    "index_month",
    "missing_rules",
    "price_factor",
    "round_amount",
    "variation_value",
    "without_index",
]

ZERO = Decimal(0)
HUNDRED = Decimal(100)
INDEX_LAG_DAYS = 49  # FIDIC 13.7: indices for the date 49 days before the last day of the period


@dataclass(frozen=True, slots=True)
class Index:
    """One cost index of the adjustment formula: weighting b, base value Lo, values by month (YYYY-MM)."""

    code: str
    weight: Decimal
    base_value: Decimal
    values: Mapping[str, Decimal] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Terms:
    """The contract's money terms an IPC needs (percentages as 0..100)."""

    contract_sum: Decimal
    retention_pct: Decimal | None
    retention_cap_pct: Decimal | None
    release_at_taking_over_pct: Decimal | None
    advance_amount: Decimal | None
    advance_recovery_pct: Decimal | None
    advance_recovery_start_pct: Decimal | None
    vat_pct: Decimal | None = None
    min_ipc_amount: Decimal | None = None
    indexation: bool = False
    fixed_part: Decimal | None = None
    indices: Sequence[Index] = ()
    taking_over_on: date | None = None
    defects_expiry_on: date | None = None


@dataclass(frozen=True, slots=True)
class Progress:
    """What is valued to date at the cut-off (each figure already rounded line by line)."""

    cutoff: date
    measured_work: Decimal
    variations: Decimal = ZERO
    contract_sums: Decimal = ZERO
    materials_on_site: Decimal = ZERO
    cap_amount: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Previous:
    """The cumulative figures of the last certified IPC (all zero before the first)."""

    measured_work: Decimal = ZERO
    gross_to_date: Decimal = ZERO
    price_adjustment: Decimal = ZERO
    retention: Decimal = ZERO
    retention_released: Decimal = ZERO
    advance_recovered: Decimal = ZERO
    certified: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class Totals:
    """A certificate: cumulative figures, deductions negative, and what is due this period."""

    measured_work: Decimal
    variations: Decimal
    contract_sums: Decimal
    materials_on_site: Decimal
    price_adjustment: Decimal | None
    gross_to_date: Decimal
    previous_certified: Decimal
    retention: Decimal
    retention_released: Decimal
    advance_recovered: Decimal
    net_this_period: Decimal
    vat: Decimal | None
    due_this_period: Decimal
    price_adjustment_to_date: Decimal
    certified_to_date: Decimal
    below_minimum: bool

    def as_previous(self) -> Previous:
        """These figures as the next IPC's previous certificate."""
        return Previous(
            self.measured_work,
            self.gross_to_date,
            self.price_adjustment_to_date,
            -self.retention,
            self.retention_released,
            -self.advance_recovered,
            self.certified_to_date,
        )


def round_amount(value: Decimal, policy: RoundingPolicy) -> Decimal:
    """An amount at the project's amount places and rounding mode."""
    return quantize(value, policy.amount_dp, policy.mode)


def missing_rules(t: Terms) -> list[str]:
    """The rules a certificate needs that the contract has not set (certify is refused while any is)."""
    out = []
    if t.retention_pct is None:
        out.append("retention_pct")
    elif t.retention_pct > 0:
        if t.retention_cap_pct is None:
            out.append("retention_cap_pct")
        if t.release_at_taking_over_pct is None:
            out.append("retention_release_at_taking_over_pct")
    if t.advance_amount:
        if t.advance_recovery_pct is None:
            out.append("advance_recovery_pct")
        if t.advance_recovery_start_pct is None:
            out.append("advance_recovery_start_pct")
    if t.indexation and not t.indices:
        out.append("indices")
    return out


def index_month(cutoff: date) -> str:
    """The month (YYYY-MM) whose index values apply to a period ending on `cutoff`."""
    d = cutoff - timedelta(days=INDEX_LAG_DAYS)
    return f"{d.year:04d}-{d.month:02d}"


def price_factor(t: Terms, cutoff: date) -> Decimal | None:
    """Pn - 1 for the period (None when an index has no value for the month)."""
    month = index_month(cutoff)
    with engine_context():
        total = t.fixed_part or ZERO
        for ix in t.indices:
            value = ix.values.get(month)
            if value is None:
                return None
            total += ix.weight * value / ix.base_value
        return total - 1


def variation_value(claimed: Decimal, rate_basis: str | None, profit_pct: Decimal | None) -> Decimal:
    """A variation's value: cost plus profit when built up from cost (INTERNAL, FIDIC 12.3), else as
    priced at contract rates (EXTERNAL rates already hold profit)."""
    if rate_basis != "INTERNAL":
        return claimed
    if profit_pct is None:
        raise ValueError("profit_pct")
    with engine_context():
        return claimed * (1 + profit_pct / HUNDRED)


def _retention(t: Terms, base: Decimal, cutoff: date, policy: RoundingPolicy) -> tuple[Decimal, Decimal]:
    pct = t.retention_pct or ZERO
    with engine_context():
        held = base * pct / HUNDRED
        if t.retention_cap_pct is not None:
            held = min(held, t.contract_sum * t.retention_cap_pct / HUNDRED)
        held = round_amount(max(held, ZERO), policy)
        if t.defects_expiry_on is not None and t.defects_expiry_on <= cutoff:
            return held, held
        if t.taking_over_on is not None and t.taking_over_on <= cutoff:
            share = (t.release_at_taking_over_pct or ZERO) / HUNDRED
            return held, round_amount(held * share, policy)
    return held, ZERO


def _advance(t: Terms, gross: Decimal, prev: Previous, policy: RoundingPolicy) -> Decimal:
    advance = t.advance_amount or ZERO
    if advance <= 0:
        return ZERO
    with engine_context():
        start = t.contract_sum * (t.advance_recovery_start_pct or ZERO) / HUNDRED
        if gross <= start:
            return prev.advance_recovered
        period = gross - prev.gross_to_date
        take = round_amount(max(period, ZERO) * (t.advance_recovery_pct or ZERO) / HUNDRED, policy)
        return min(advance, prev.advance_recovered + take)


def compute(t: Terms, p: Progress, prev: Previous, policy: RoundingPolicy) -> Totals:
    """One certificate from the contract terms, progress to date and the previous certificate."""
    pa_period: Decimal | None = None
    if t.indexation:
        factor = price_factor(t, p.cutoff)
        if factor is not None:
            with engine_context():
                pa_period = round_amount((p.measured_work - prev.measured_work) * factor, policy)
    pa_to_date = prev.price_adjustment + (pa_period or ZERO)
    with engine_context():
        work = p.measured_work + p.variations + p.contract_sums + pa_to_date
        gross = work + p.materials_on_site
        held, released = _retention(t, work, p.cutoff, policy)
        recovered = _advance(t, gross, prev, policy)
        net_to_date = gross - held + released - recovered
        net = net_to_date - prev.certified
        if p.cap_amount is not None:
            net = min(net, p.cap_amount)
        vat = None if t.vat_pct is None else round_amount(net * t.vat_pct / HUNDRED, policy)
        due = net + (vat or ZERO)
    below = t.min_ipc_amount is not None and net < t.min_ipc_amount
    out = Totals(
        p.measured_work,
        p.variations,
        p.contract_sums,
        p.materials_on_site,
        pa_to_date if t.indexation else None,
        gross,
        prev.certified,
        -held,
        released,
        -recovered,
        net,
        vat,
        due,
        pa_to_date,
        prev.certified + net,
        below,
    )
    rounded: dict[str, Any] = {}
    for f in fields(out):
        v = getattr(out, f.name)
        if isinstance(v, Decimal):
            rounded[f.name] = round_amount(v, policy)
    return replace(out, **rounded)


def without_index(t: Terms) -> Terms:
    """The same terms with indexation off (drafts show the rest while an index value is missing)."""
    return replace(t, indexation=False)
