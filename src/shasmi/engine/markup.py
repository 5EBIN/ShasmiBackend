"""The one markup schedule (`markup_rules`): how a net rate becomes a gross rate.

Rules have a label (Overheads, Profit, Risk), a scope (the whole project, or a bill, level or
item), an optional cost category (M, L, P, S, O) and a kind:

* PERCENT: for each label, the most specific rule wins for an item and category: the nearest
  scope (item, then its parents, then the project), then an exact category over "all".
  That is how a bill or item overrides the project markup (RIB Candy: markup by item, trade,
  page range or resource type). Different labels all apply, in `sort_order`.
  Each rule has its own `compound` switch (Sebin, 25 Dec 2026, following Procore's
  "Compounds All Above" and Sage's "include previous markups"): off, the percentage is taken on
  net cost; on, it is taken on net cost plus every applied markup above it in `sort_order`.
  6% overheads then 5% profit on 100: 111.00 with profit flat, 111.30 with profit compound.
* LUMP_SUM: a fixed amount for its scope (and category, if set), spread over the items in scope
  pro rata to their net cost in that category, so it lands in the item rates and the bills.
  Lump sums are added after percentages and are not compounded.

Provisional and prime-cost sums are outside the schedule (see `boq`). Markups change gross rates
only; the tender sum is always the sum of the priced bills, so a markup can never make the
summary and the bills disagree (wireframe deep review A2).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from shasmi.engine.errors import CalcCode, CalcError
from shasmi.engine.rates import Category

__all__ = ["MarkupKind", "MarkupRule", "MarkupSchedule"]

_ONE = Decimal(1)
_HUNDRED = Decimal(100)


class MarkupKind(StrEnum):
    """Schema CHECK on markup_rules.kind."""

    PERCENT = "PERCENT"
    LUMP_SUM = "LUMP_SUM"


@dataclass(frozen=True, slots=True)
class MarkupRule:
    """One row of markup_rules. `scope` None = the whole project; `category` None = all."""

    rule_id: str
    label: str
    kind: MarkupKind
    value: Decimal
    scope: str | None = None
    category: Category | None = None
    sort_order: int = 0
    compound: bool = False  # take the % on net cost plus the markups above it


@dataclass(frozen=True, slots=True)
class MarkupSchedule:
    """All markup rules of a project."""

    rules: tuple[MarkupRule, ...] = ()

    def __post_init__(self) -> None:
        """Refuse a percentage that would take a gross rate below zero."""
        for rule in self.rules:
            if rule.kind is MarkupKind.PERCENT and rule.value <= -_HUNDRED:
                raise CalcError(CalcCode.BAD_INPUT, "a markup can't be -100% or less", subject=rule.rule_id)

    @property
    def percent_rules(self) -> tuple[MarkupRule, ...]:
        """PERCENT rules only."""
        return tuple(r for r in self.rules if r.kind is MarkupKind.PERCENT)

    @property
    def lump_rules(self) -> tuple[MarkupRule, ...]:
        """LUMP_SUM rules only."""
        return tuple(r for r in self.rules if r.kind is MarkupKind.LUMP_SUM)

    def scoped_at(self) -> set[str]:
        """Node ids that have PERCENT rules of their own."""
        return {r.scope for r in self.percent_rules if r.scope is not None}

    def factor(self, chain: Sequence[str], category: Category) -> Decimal:
        """Gross/net factor for one category of an item whose scope chain is `chain`.

        `chain` lists the item id first, then each parent up to the bill.
        """
        depth = {node: i for i, node in enumerate(chain)}
        far = len(chain)
        chosen: dict[str, tuple[tuple[int, int], MarkupRule]] = {}
        for rule in self.percent_rules:
            if rule.category is not None and rule.category is not category:
                continue
            if rule.scope is None:
                where = far
            elif rule.scope in depth:
                where = depth[rule.scope]
            else:
                continue
            rank = (where, 0 if rule.category is not None else 1)
            best = chosen.get(rule.label)
            if best is None or rank < best[0]:
                chosen[rule.label] = (rank, rule)
        applied = sorted((rule for _, rule in chosen.values()), key=lambda r: (r.sort_order, r.label))
        out = _ONE  # net cost plus the markups applied so far, per unit of net cost
        for rule in applied:
            out += (out if rule.compound else _ONE) * rule.value / _HUNDRED
        return out
