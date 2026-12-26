"""Bid leveling arithmetic: normalise quotes into the package currency, plug gaps, flag outliers.

Pure functions (no database). Rates are normalised exactly (rate x currency rate x (1 - discount)) and
rounded once, with the project's rounding policy, the way the BOQ engine rounds: `policy.rate` for unit
rates and `policy.extend(qty, rate)` for amounts, so a pushed rate and its levelled amount agree with
what the BOQ will show. Not stated is never included: a line with no price is MISSING unless the bidder
said INCLUDED (priced elsewhere in their bid) or a plug fills it. A plug is ours, never the bidder's
price, so plugs are totalled apart (`plug_totals`) and the bidder's own total holds only what they
priced. Alternates sit outside every total until awarded.

Outliers use the modified z-score of Iglewicz and Hoaglin, |0.6745 (x - median) / MAD| > 3.5, over the
bidders' normalised rates on a row with at least three priced bids (NIST/SEMATECH e-Handbook of
Statistical Methods, 1.3.5.17 Detection of Outliers).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from statistics import median
from typing import Literal

from shasmi.engine import RoundingPolicy

__all__ = ["Bid", "Cell", "Line", "Result", "Row", "factor_of", "level"]

_ONE = Decimal(1)
_HUNDRED = Decimal(100)
_Z = Decimal("0.6745")
_Z_LIMIT = Decimal("3.5")
_MIN_FOR_OUTLIER = 3
Flag = Literal["MISSING", "EXCLUDED", "QUALIFIED", "OUTLIER", "ALTERNATE"]


@dataclass(frozen=True, slots=True)
class Row:
    """One thing being priced: a BOQ item, a resource (material packages) or an alternate."""

    key: str
    qty: Decimal | None
    own_rate: Decimal | None
    alternate: bool = False


@dataclass(frozen=True, slots=True)
class Line:
    """One bidder's line on a row, as entered (quote currency, before discount)."""

    scope: str
    rate: Decimal | None = None
    lump_sum: Decimal | None = None
    plug_source: str | None = None
    plug_quote: str | None = None
    gap_allowance: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Bid:
    """One quote: its normalising factor (None when its currency can't be converted) and its lines."""

    quote_id: str
    factor: Decimal | None
    fx: Decimal | None
    lines: Mapping[str, Line]
    impacts: Sequence[Decimal] = ()


@dataclass(slots=True)
class Cell:
    """One bidder's normalised price on one row."""

    quote_id: str
    scope: str
    rate: Decimal | None = None
    amount: Decimal | None = None
    plugged: bool = False
    flags: list[Flag] = field(default_factory=list)
    exact: Decimal | None = None  # the bidder's exact normalised rate (outliers, other-bidder plugs)


@dataclass(frozen=True, slots=True)
class Result:
    """Cells per row key, and per quote id: the bidder's own total, plugs, qualifications, missing rows."""

    cells: Mapping[str, list[Cell]]
    totals: Mapping[str, Decimal]
    plug_totals: Mapping[str, Decimal]
    qualification_totals: Mapping[str, Decimal]
    missing: Mapping[str, int]


def factor_of(fx: Decimal | None, discount_pct: Decimal | None) -> Decimal | None:
    """Quote-currency price to package-currency price after discount; None when there is no rate."""
    if fx is None:
        return None
    return fx * (_ONE - (discount_pct or Decimal(0)) / _HUNDRED)


def _priced(line: Line) -> bool:
    return line.scope != "EXCLUDED" and (line.rate is not None or line.lump_sum is not None)


def _own(cell: Cell, row: Row, line: Line, factor: Decimal, policy: RoundingPolicy) -> None:
    if line.rate is not None:
        cell.exact = line.rate * factor
        cell.rate = policy.rate(cell.exact)
        cell.amount = policy.extend(row.qty, cell.exact) if row.qty is not None else None
    if line.lump_sum is not None:
        cell.amount = policy.amount(line.lump_sum * factor)
        if cell.exact is None and row.qty:
            cell.exact = line.lump_sum * factor / row.qty
    if line.scope == "QUALIFIED":
        cell.flags.append("QUALIFIED")
    if line.scope == "ALTERNATE":
        cell.flags.append("ALTERNATE")


def _plug_rate(row: Row, line: Line, exact: Mapping[tuple[str, str], Decimal]) -> Decimal | None:
    if line.plug_source == "OWN_RATE":
        return row.own_rate
    if line.plug_source == "OTHER_BIDDER" and line.plug_quote is not None:
        return exact.get((line.plug_quote, row.key))
    return None


def _gap(
    cell: Cell, row: Row, line: Line | None, exact: Mapping[tuple[str, str], Decimal], policy: RoundingPolicy
) -> None:
    cell.flags.append("EXCLUDED" if line is not None and line.scope == "EXCLUDED" else "MISSING")
    if line is None:
        return
    rate = _plug_rate(row, line, exact)
    if rate is not None and row.qty is not None:
        cell.rate, cell.amount, cell.plugged = policy.rate(rate), policy.extend(row.qty, rate), True
    elif line.plug_source is None and line.gap_allowance is not None:
        cell.amount, cell.plugged = policy.amount(line.gap_allowance), True


def _outliers(cells: list[Cell]) -> None:
    xs = [c.exact for c in cells if c.exact is not None and not c.plugged]
    if len(xs) < _MIN_FOR_OUTLIER:
        return
    m = median(xs)
    mad = median([abs(x - m) for x in xs])
    if mad == 0:
        return
    for c in cells:
        if c.exact is not None and not c.plugged and abs(_Z * (c.exact - m) / mad) > _Z_LIMIT:
            c.flags.append("OUTLIER")


def _first_pass(rows: Sequence[Row], bids: Sequence[Bid], policy: RoundingPolicy) -> dict[str, list[Cell]]:
    out: dict[str, list[Cell]] = {}
    for row in rows:
        cells = []
        for bid in bids:
            line = bid.lines.get(row.key)
            cell = Cell(bid.quote_id, line.scope if line is not None else "NOT_STATED")
            if bid.factor is not None and line is not None and _priced(line):
                _own(cell, row, line, bid.factor, policy)
            elif bid.factor is not None and line is not None and line.scope == "INCLUDED":
                cell.amount = policy.amount(Decimal(0))
            cells.append(cell)
        out[row.key] = cells
    return out


def level(rows: Sequence[Row], bids: Sequence[Bid], policy: RoundingPolicy) -> Result:
    """Level every bid on every row (see the module docstring for the rules)."""
    cells = _first_pass(rows, bids, policy)
    exact = {(c.quote_id, k): c.exact for k, cs in cells.items() for c in cs if c.exact is not None}
    zero = policy.amount(Decimal(0))
    totals = {b.quote_id: zero for b in bids if b.factor is not None}
    plugs, missing = dict(totals), {b.quote_id: 0 for b in bids}
    for row in rows:
        for bid, cell in zip(bids, cells[row.key], strict=True):
            if bid.factor is None:
                cell.flags.append("MISSING")
            elif cell.amount is None:
                _gap(cell, row, bid.lines.get(row.key), exact, policy)
            if row.alternate or bid.factor is None:
                missing[bid.quote_id] += 0 if row.alternate else 1
                continue
            if cell.amount is None:
                missing[bid.quote_id] += 1
            elif cell.plugged:
                plugs[bid.quote_id] += cell.amount
            else:
                totals[bid.quote_id] += cell.amount
        _outliers(cells[row.key])
    quals = {
        b.quote_id: sum((policy.amount(i * b.fx) for i in b.impacts), zero) for b in bids if b.fx is not None
    }
    return Result(cells, totals, plugs, quals, missing)
