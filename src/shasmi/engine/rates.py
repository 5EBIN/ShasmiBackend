"""Resource rates: simple resources, complex resources (recipes, gangs, all-in labour) and FX.

A simple resource has a base rate in its own currency, converted to the project currency with the
project's exchange table. A complex resource is a recipe of other resources:

    rate = sum(child rate x coefficient x (1 + wastage% / 100)) / per

`per` is the quantity the recipe makes (1 m3 of concrete, 1 gang-hour), so a gang of a foreman
and four labourers is a complex resource with per = 1 hr, and all-in labour (wage, visa,
accommodation, transport per hour) is a complex labour resource whose parts are labour costs.
Coefficients come from formulas (`complex_resource_lines.formula_expr`).

Every rate is also split by cost category (M, L, P, S, O) from its *leaf* resources, so a
concrete recipe that includes a pump and placing labour shows that cost under P and L, not all
under M (wireframe deep review A10). Values stay exact (ENGINE_CTX); nothing is rounded here.
Cycles and missing children are refused with CalcError, found by an iterative topological sort.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from shasmi.engine.errors import CalcCode, CalcError, guarded
from shasmi.engine.formula import compile_formula, evaluate

__all__ = [
    "Category",
    "ComponentLine",
    "FxTable",
    "Resource",
    "ResourceRate",
    "Split",
    "add_split",
    "resolve_rates",
    "scale_split",
]

_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)


class Category(StrEnum):
    """Cost categories (schema CHECK on project_resources.category)."""

    M = "M"  # material
    L = "L"  # labour
    P = "P"  # plant
    S = "S"  # subcontract
    O = "O"  # other  # noqa: E741


Split = dict[Category, Decimal]
"""Rate or amount by category; categories with nothing are left out."""


def add_split(into: Split, other: Mapping[Category, Decimal], factor: Decimal = _ONE) -> None:
    """Add `other x factor` into `into`, in place."""
    for cat, value in other.items():
        into[cat] = into.get(cat, _ZERO) + value * factor


def scale_split(split: Mapping[Category, Decimal], factor: Decimal) -> Split:
    """Return `split x factor`."""
    return {cat: value * factor for cat, value in split.items()}


@dataclass(frozen=True, slots=True)
class ComponentLine:
    """One line of a complex resource: `formula` gives the coefficient (`'0.4 * 1.05'`)."""

    child: str
    formula: str
    wastage_pct: Decimal = _ZERO


@dataclass(frozen=True, slots=True)
class Resource:
    """A resource as the engine sees it. Lines make it complex; `base_rate` is then ignored."""

    code: str
    category: Category
    unit: str
    base_rate: Decimal = _ZERO
    currency: str | None = None  # None = the project currency
    lines: tuple[ComponentLine, ...] = ()
    per: Decimal = _ONE

    @property
    def complex(self) -> bool:
        """True when the rate comes from component lines."""
        return bool(self.lines)


@dataclass(frozen=True, slots=True)
class FxTable:
    """Exchange rates into the project currency: 1 unit of `currency` = `rates[currency]`."""

    project_currency: str
    rates: Mapping[str, Decimal] = field(default_factory=dict)

    def to_project(self, amount: Decimal, currency: str | None, subject: str) -> Decimal:
        """Convert an amount; a missing or non-positive rate raises CalcError."""
        if currency is None or currency == self.project_currency:
            return amount
        rate = self.rates.get(currency)
        if rate is None or rate <= 0:
            raise CalcError(
                CalcCode.MISSING_FX, f"no exchange rate {currency}->{self.project_currency}", subject=subject
            )
        return amount * rate


@dataclass(frozen=True, slots=True)
class ResourceRate:
    """Exact rate in project currency, its category split and its low-level code (depth)."""

    rate: Decimal
    split: Split
    level: int  # 0 = simple; a complex resource is 1 + the deepest child


def _line_factor(line: ComponentLine, owner: str) -> Decimal:
    try:
        coefficient = evaluate(compile_formula(line.formula))
    except CalcError as exc:
        exc.subject = exc.subject or f"{owner}/{line.child}"
        raise
    if coefficient < 0 or line.wastage_pct < 0:
        raise CalcError(CalcCode.BAD_INPUT, "coefficients and wastage must not be negative", subject=owner)
    return coefficient * (_ONE + line.wastage_pct / _HUNDRED)


def resolve_rates(
    resources: Mapping[str, Resource],
    fx: FxTable,
    only: Iterable[str] | None = None,
    known: Mapping[str, ResourceRate] | None = None,
) -> dict[str, ResourceRate]:
    """Rates for every resource, or for `only` (plus what they need that `known` doesn't hold).

    `known` holds rates that are still valid; the ripple passes the previous rates so that only
    changed resources and the recipes above them are recomputed.
    """
    with guarded():
        prior = known or {}
        roots = resources.keys() if only is None else only
        wanted = _closure(resources, roots, prior)
        return _resolve(resources, wanted, fx, prior)


def _closure(
    resources: Mapping[str, Resource], roots: Iterable[str], prior: Mapping[str, ResourceRate]
) -> set[str]:
    seen: set[str] = set()
    todo = list(roots)
    root_set = set(todo)
    while todo:
        code = todo.pop()
        if code in seen or (code in prior and code not in root_set):
            continue
        res = resources.get(code)
        if res is None:
            raise CalcError(CalcCode.MISSING_RESOURCE, f"unknown resource {code}", subject=code)
        seen.add(code)
        todo.extend(line.child for line in res.lines)
    return seen


def _resolve(
    resources: Mapping[str, Resource], wanted: set[str], fx: FxTable, prior: Mapping[str, ResourceRate]
) -> dict[str, ResourceRate]:
    waiting: dict[str, int] = {}
    parents: dict[str, list[str]] = {}
    for code in wanted:
        children = {line.child for line in resources[code].lines}
        if code in children:
            raise CalcError(CalcCode.CYCLE, f"{code} uses itself", subject=code)
        children &= wanted
        waiting[code] = len(children)
        for child in children:
            parents.setdefault(child, []).append(code)
    ready = deque(code for code, n in waiting.items() if n == 0)
    out: dict[str, ResourceRate] = {}
    done = _Chain(out, prior)
    while ready:
        code = ready.popleft()
        out[code] = _rate_of(resources[code], done, fx)
        for parent in parents.get(code, ()):
            waiting[parent] -= 1
            if waiting[parent] == 0:
                ready.append(parent)
    if len(out) != len(wanted):
        stuck = sorted(wanted - out.keys())
        raise CalcError(CalcCode.CYCLE, "resources use each other: " + ", ".join(stuck), subject=stuck[0])
    return out


class _Chain:
    """Look up a rate computed in this pass first, then a still-valid prior one."""

    __slots__ = ("first", "second")

    def __init__(self, first: Mapping[str, ResourceRate], second: Mapping[str, ResourceRate]) -> None:
        self.first = first
        self.second = second

    def __getitem__(self, code: str) -> ResourceRate:
        found = self.first.get(code)
        return found if found is not None else self.second[code]


def _rate_of(res: Resource, done: _Chain, fx: FxTable) -> ResourceRate:
    if not res.complex:
        if res.base_rate < 0:
            raise CalcError(CalcCode.BAD_INPUT, "rates must not be negative", subject=res.code)
        rate = fx.to_project(res.base_rate, res.currency, res.code)
        return ResourceRate(rate, {res.category: rate} if rate else {}, 0)
    if res.per <= 0:
        raise CalcError(CalcCode.BAD_INPUT, "per must be above zero", subject=res.code)
    split: Split = {}
    level = 0
    for line in res.lines:
        child = done[line.child]
        add_split(split, child.split, _line_factor(line, res.code) / res.per)
        level = max(level, child.level + 1)
    return ResourceRate(sum(split.values(), _ZERO), split, level)
