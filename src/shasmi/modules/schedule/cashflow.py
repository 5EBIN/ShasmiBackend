"""Monthly cash flow and S-curve maths (Sprint 3 T9): pure Decimal, no database or clock.

The forecast runs the contract's own IPC rules (`post_contract.certificate.compute`) on the planned value
of work, the standard contractor cash flow method (value of work by month, less retention and advance
recovery, received after the payment delay): one certificate per month with the cut-off on its last day,
cumulative to date as FIDIC 2017 14.3 has it, so retention, its release at taking-over and after the
defects period (14.9), advance repayment (14.2.3), the minimum IPC (14.6) and price adjustment (13.7) all
come from the same code as a real certificate. Each certificate's net (VAT left out: it is collected for
the tax authority, not the contractor's money) is received `delay_days` after its cut-off; the advance
(14.2) is received in the first month.

Cost index values for months not yet published can come from an `IndexForecast` (the ForecastPort seam).
They feed only this forecast, never an IPC, and the default suggests nothing, so a month with no published
value has no price adjustment. Actuals are the certified IPCs (value certified in the cut-off's month) and
the payments recorded on them (cash received in the month paid).
"""

from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol

from shasmi.engine.rounding import RoundingPolicy
from shasmi.modules.post_contract import certificate as cert

__all__ = [
    "MAX_MONTHS",
    "NO_FORECAST",
    "Actual",
    "IndexForecast",
    "Month",
    "Plan",
    "Record",
    "add_months",
    "earned_value",
    "forecast",
    "month_end",
    "month_of",
]

ZERO = Decimal(0)
MAX_MONTHS = 480  # 40 years from the first month: a guard against a far-off defects date


class IndexForecast(Protocol):
    """ForecastPort seam: suggested values of a cost index for months with no published value."""

    def suggest(self, code: str, months: Sequence[str]) -> Mapping[str, Decimal]:
        """Values by month (YYYY-MM) for the months it can forecast (may be empty)."""
        ...


class _NoForecast:
    """No model behind the seam yet: suggests nothing."""

    def suggest(self, code: str, months: Sequence[str]) -> Mapping[str, Decimal]:
        """Nothing."""
        return {}


NO_FORECAST: IndexForecast = _NoForecast()


@dataclass(frozen=True, slots=True)
class Plan:
    """The forecast's inputs: planned value per month (first of the month) and the assumptions."""

    months: Mapping[date, Decimal]
    delay_days: int
    start_month: date | None = None


@dataclass(frozen=True, slots=True)
class Actual:
    """A certified IPC: its cut-off, gross to date, net certified this period and the date it was paid."""

    cutoff: date
    gross_to_date: Decimal
    net_this_period: Decimal
    paid_on: date | None = None


@dataclass(frozen=True, slots=True)
class Record:
    """What has happened: the certified IPCs and the date the series is read on."""

    as_of: date
    actuals: Sequence[Actual] = ()


@dataclass(frozen=True, slots=True)
class _Forecast:
    first: date
    cash: Mapping[date, Decimal]
    held: Mapping[date, Decimal]
    recovered: Mapping[date, Decimal]


@dataclass(frozen=True, slots=True)
class Month:
    """One month of the series (balances are cumulative; actuals None where they don't apply)."""

    month: date
    planned_value: Decimal
    certified_value: Decimal | None
    cash_in_forecast: Decimal
    cash_in_actual: Decimal | None
    retention_held: Decimal
    advance_recovered: Decimal
    cumulative_forecast: Decimal
    cumulative_actual: Decimal | None


def month_of(d: date) -> date:
    """The first day of the month `d` falls in."""
    return d.replace(day=1)


def month_end(m: date) -> date:
    """The last day of month `m`."""
    return m.replace(day=calendar.monthrange(m.year, m.month)[1])


def add_months(m: date, n: int) -> date:
    """The first of the month `n` months after `m`."""
    k = m.year * 12 + m.month - 1 + n
    return date(k // 12, k % 12 + 1, 1)


def _span(first: date, last: date) -> list[date]:
    out: list[date] = []
    m = first
    while m <= last and len(out) < MAX_MONTHS:
        out.append(m)
        m = add_months(m, 1)
    return out


def _with_forecast(t: cert.Terms, months: Sequence[date], fc: IndexForecast) -> cert.Terms:
    if not t.indexation or not t.indices:
        return t
    keys = sorted({cert.index_month(month_end(m)) for m in months})
    indices = []
    for ix in t.indices:
        missing = [k for k in keys if k not in ix.values]
        suggested = dict(fc.suggest(ix.code, missing)) if missing else {}
        indices.append(replace(ix, values={**suggested, **ix.values}))
    return replace(t, indices=tuple(indices))


def _last_rule_month(t: cert.Terms, last_plan: date) -> date:
    out = last_plan
    for d in (t.taking_over_on, t.defects_expiry_on):
        if d is not None:
            out = max(out, month_of(d))
    return out


def forecast(
    t: cert.Terms, plan: Plan, record: Record, policy: RoundingPolicy, fc: IndexForecast = NO_FORECAST
) -> list[Month]:
    """The monthly series from the plan (empty with no plan), with actuals up to the record's as-of."""
    if not plan.months:
        return []
    planned = sorted(plan.months)
    first = min(planned[0], plan.start_month or planned[0])
    cert_months = _span(first, _last_rule_month(t, planned[-1]))
    terms = _with_forecast(t, cert_months, fc)
    cash: dict[date, Decimal] = {}
    if t.advance_amount:
        cash[first] = t.advance_amount
    held: dict[date, Decimal] = {}
    recovered: dict[date, Decimal] = {}
    prev, cum = cert.Previous(), ZERO
    for i, m in enumerate(cert_months):
        cum += plan.months.get(m, ZERO)
        cutoff = month_end(m)
        out = cert.compute(terms, cert.Progress(cutoff, cum), prev, policy)
        if out.below_minimum and i < len(cert_months) - 1:
            continue  # FIDIC 14.6: not certified this month; the amount rolls into the next certificate
        prev = out.as_previous()
        held[m] = -out.retention - out.retention_released
        recovered[m] = -out.advance_recovered
        paid = month_of(cutoff + timedelta(days=plan.delay_days))
        cash[paid] = cash.get(paid, ZERO) + out.net_this_period
    return _series(_Forecast(first, cash, held, recovered), plan, record)


def _series(f: _Forecast, plan: Plan, record: Record) -> list[Month]:
    cash, held, recovered = f.cash, f.held, f.recovered
    certified: dict[date, Decimal] = {}
    received: dict[date, Decimal] = {}
    gross = ZERO
    for a in sorted(record.actuals, key=lambda a: a.cutoff):
        m = month_of(a.cutoff)
        certified[m] = certified.get(m, ZERO) + a.gross_to_date - gross
        gross = a.gross_to_date
        if a.paid_on is not None:
            received[month_of(a.paid_on)] = received.get(month_of(a.paid_on), ZERO) + a.net_this_period
    keys = [*cash, *held, *certified, *received]
    now = month_of(record.as_of)
    rows: list[Month] = []
    run_f = run_a = ZERO
    ret = adv = ZERO
    for m in _span(min([f.first, *keys]), max(keys)):
        ret, adv = held.get(m, ret), recovered.get(m, adv)
        run_f += cash.get(m, ZERO)
        past = m <= now
        got = received.get(m, ZERO if past else None)
        if got is not None:
            run_a += got
        rows.append(
            Month(
                m,
                plan.months.get(m, ZERO),
                certified.get(m),
                cash.get(m, ZERO),
                got,
                ret,
                adv,
                run_f,
                run_a if past or m in received else None,
            )
        )
    return rows


def earned_value(plan: Mapping[date, Decimal], work_to_date: Decimal, as_of: date) -> tuple[Decimal, Decimal]:
    """Planned value to the end of `as_of`'s month and earned value (the work certified to date)."""
    now = month_of(as_of)
    return sum((v for m, v in plan.items() if m <= now), ZERO), work_to_date
