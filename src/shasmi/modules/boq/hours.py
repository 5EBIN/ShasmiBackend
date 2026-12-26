"""Labour and plant hours, and crew durations, out of the build-ups (track T10).

For every priced worksheet line the quantity per item (the same figure the resource summary adds up,
`qty x line quantity / per / divisor`) is expanded through complex resources and crews to its leaf
resources. Labour (L) and plant (P) leaves measured in hours add to the hours; leaves measured in days
add as days x `hours_per_day`, the company's working day (org_settings.working_day_hours, default 8, the
UAE normal working day, Federal Decree-Law 33/2021 Art. 17). A line on a crew also gives the crew's time:
quantity / output, in hours (output per HOUR) or days (per DAY); an item's duration is the sum of its crew
lines' time in days (hours / `hours_per_day`). With no working day known, day figures are left out.

Exact values throughout; figures are given at the quantity scale (Kind.QTY), and the totals are the sums
of the given per-resource figures, so they add up as printed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from shasmi.adapters.db import estimate_repo
from shasmi.core.money import Kind
from shasmi.engine import Category, Estimate, Flag, LineType, Resource, Workbook, compile_formula, evaluate
from shasmi.modules.boq.crews import period_of

__all__ = ["Hours", "hours_of"]

_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class Hours:
    """Hours by item (node id) and by leaf resource code, and the project totals."""

    items: dict[str, tuple[Decimal, Decimal, Decimal | None]]  # labour, plant, duration_days
    resources: dict[str, tuple[Decimal, Decimal]]  # labour, plant
    labour: Decimal
    plant: Decimal


class _Leaves:
    """Leaf resource quantities per unit of a resource, through recipes (memoised; cycles were refused
    by the engine before this runs)."""

    def __init__(self, resources: Mapping[str, Resource]) -> None:
        self.res = resources
        self.memo: dict[str, dict[str, Decimal]] = {}

    def of(self, code: str) -> dict[str, Decimal]:
        if code in self.memo:
            return self.memo[code]
        r = self.res[code]
        out: dict[str, Decimal] = {}
        if not r.lines:
            out[code] = _ONE
        for ln in r.lines:
            k = evaluate(compile_formula(ln.formula))
            if ln.wastage_pct:
                k *= _ONE + ln.wastage_pct / _HUNDRED
            k /= r.per
            for leaf, q in self.of(ln.child).items():
                out[leaf] = out.get(leaf, _ZERO) + q * k
        self.memo[code] = out
        return out


def _hours(r: Resource, qty: Decimal, hpd: Decimal | None) -> Decimal | None:
    period = period_of(r.unit)
    if period == "HOUR":
        return qty
    if period == "DAY" and hpd is not None:
        return qty * hpd
    return None


def hours_of(
    wb: Workbook,
    rows: estimate_repo.EstimateRows,
    crews: Sequence[Mapping[str, Any]],
    hours_per_day: Decimal | None = None,
    only: frozenset[str] | None = None,
) -> Hours:
    """Hours and durations of a priced project (items as the resource summary counts them; `only`: just
    these item ids, as a print of some bills)."""
    est: Estimate = wb.estimate()
    leaves = _Leaves(est.resources)
    crew_per = {str(c["resource_code"]): str(c["per"]) for c in crews}
    lines = {str(w["id"]): w for w in rows.worksheet_lines}
    by_item: dict[str, tuple[Decimal, Decimal, Decimal | None]] = {}
    by_res: dict[str, list[Decimal]] = {}
    for key, item in est.items.items():
        r = wb.items.get(key)
        if (
            (only is not None and key not in only)
            or r is None
            or item.qty is None
            or item.omitted
            or not r.lines
            or Flag.OVERRIDE in r.flags
        ):
            continue
        lab = pla = _ZERO
        days: Decimal | None = None
        unknown = False
        for lr in r.lines:
            w = lines.get(lr.line_id)
            if w is None or w["line_type"] != LineType.RESOURCE.value:
                continue
            code = str(w["resource_code"])
            q = item.qty * lr.quantity / w["per"] / item.divisor
            for leaf, k in leaves.of(code).items():
                res = est.resources[leaf]
                if res.category not in {Category.L, Category.P}:
                    continue
                h = _hours(res, q * k, hours_per_day)
                if h is None:
                    continue
                slot = by_res.setdefault(leaf, [_ZERO, _ZERO])
                if res.category is Category.L:
                    lab, slot[0] = lab + h, slot[0] + h
                else:
                    pla, slot[1] = pla + h, slot[1] + h
            per = crew_per.get(code)
            if per is not None:
                t = q / est.resources[code].per
                d = t if per == "DAY" else None if hours_per_day is None else t / hours_per_day
                unknown = unknown or d is None
                days = (days or _ZERO) + (d or _ZERO)
        if unknown:
            days = None
        if lab or pla or days is not None:
            by_item[key] = (lab, pla, days)
    qty = wb.policy
    items = {
        k: (qty.cache(Kind.QTY, a), qty.cache(Kind.QTY, b), None if c is None else qty.cache(Kind.QTY, c))
        for k, (a, b, c) in by_item.items()
    }
    res_out = {k: (qty.cache(Kind.QTY, v[0]), qty.cache(Kind.QTY, v[1])) for k, v in by_res.items()}
    return Hours(
        items,
        res_out,
        sum((v[0] for v in res_out.values()), _ZERO),
        sum((v[1] for v in res_out.values()), _ZERO),
    )
