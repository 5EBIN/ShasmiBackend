"""BOQ items and how each is priced (net side), from `boq_nodes.pricing_mode`.

Pricing modes:
* WORKSHEET: the worksheet build-up.  * PLUG: a typed plug rate, or a lump sum (below).
* SPLIT_PLUG: plug rates by category, summed.  * RATE_ONLY: a rate (worksheet, else plug) that
  is printed but not extended into the total.  * INCLUDED: priced elsewhere, zero.
* UNPRICED: zero, flagged.  * PROVISIONAL: a provisional sum, prime-cost sum or daywork sum.

Lump sums (HK DEVB TC 41/2002, kept by Sebin): a subcontractor's lump sum for a quantity gives
the BOQ rate lump / qty rounded at the policy's rate places. The rate stands and the amount
follows qty x rate; the exact lump sum stays on the cost side and the difference is reported
as `lump_sum_variance`, never hidden in a re-derived rate.

A typed rate is an override that keeps the build-up (wireframe fix: typing a rate no longer
deletes the worksheet). NET overrides the net rate and markups still apply; GROSS fixes the
printed gross rate. The build-up rate and the difference are reported.

Provisional sums (RICS NRM2 2.9; FIDIC 2017 13.4): PS amounts are carried as given, outside the
markup schedule. PC sums and daywork sums carry the tenderer's percentage addition
(profit/attendance on a PC sum, the percentage adjustment on dayworks): gross = sum x (1 + pct).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from shasmi.engine.errors import CalcCode, CalcError, guarded
from shasmi.engine.rates import Category, ResourceRate, Split
from shasmi.engine.worksheet import BuildUp, LineResult, WorksheetLine, build_up

__all__ = [
    "Flag",
    "Item",
    "NetPrice",
    "Node",
    "NodeType",
    "OverrideBasis",
    "PricingMode",
    "SumKind",
    "price_net",
]

_ZERO = Decimal(0)
_ONE = Decimal(1)
_HUNDRED = Decimal(100)


class NodeType(StrEnum):
    """Schema CHECK on boq_nodes.node_type (ITEM rows are `Item`)."""

    BILL = "BILL"
    LEVEL = "LEVEL"
    SUBLEVEL = "SUBLEVEL"
    NOTE = "NOTE"


class PricingMode(StrEnum):
    """Schema CHECK on boq_nodes.pricing_mode."""

    UNPRICED = "UNPRICED"
    PLUG = "PLUG"
    SPLIT_PLUG = "SPLIT_PLUG"
    WORKSHEET = "WORKSHEET"
    PROVISIONAL = "PROVISIONAL"
    RATE_ONLY = "RATE_ONLY"
    INCLUDED = "INCLUDED"


class SumKind(StrEnum):
    """Kinds of PROVISIONAL item."""

    PS = "PS"  # provisional sum
    PC = "PC"  # prime cost sum (nominated work or supply)
    DAYWORK = "DAYWORK"  # daywork provisional sum


class OverrideBasis(StrEnum):
    """Which rate a typed override fixes."""

    NET = "NET"
    GROSS = "GROSS"


class Flag(StrEnum):
    """Facts about a priced item that the UI shows."""

    UNPRICED = "unpriced"
    INCLUDED = "included"
    RATE_ONLY = "rate_only"
    OMITTED = "omitted"
    NO_QUANTITY = "no_quantity"
    OVERRIDE = "override"
    LUMP_SUM = "lump_sum"
    PROVISIONAL = "provisional"


@dataclass(frozen=True, slots=True)
class Node:
    """A bill, level, sub-level or note. Roots must be bills."""

    node_id: str
    node_type: NodeType
    parent_id: str | None = None


@dataclass(frozen=True, slots=True)
class Item:
    """One BOQ item with everything the engine needs to price it."""

    item_id: str
    parent_id: str
    qty: Decimal | None
    mode: PricingMode = PricingMode.UNPRICED
    plug_rate: Decimal | None = None
    plug_category: Category = Category.S
    lump_sum: Decimal | None = None
    split_plug: Mapping[Category, Decimal] = field(default_factory=dict)
    lines: tuple[WorksheetLine, ...] = ()
    divisor: Decimal = _ONE
    rate_override: Decimal | None = None  # typed rate; keeps the build-up
    rate_override_basis: OverrideBasis | None = None  # both or neither (migration 0003)
    sum_kind: SumKind | None = None
    sum_amount: Decimal | None = None
    addition_pct: Decimal = _ZERO
    omitted: bool = False

    def resources(self) -> set[str]:
        """Resource codes the worksheet uses."""
        return {line.resource for line in self.lines if line.resource}


@dataclass(frozen=True, slots=True)
class NetPrice:
    """Net side of an item: an exact unit rate and split, or a fixed sum."""

    item_id: str
    rate: Decimal | None  # exact net unit rate; None for a provisional sum
    split: Split
    flags: frozenset[Flag]
    buildup: BuildUp | None = None
    fixed_net: Decimal | None = None  # provisional: the sum as given
    fixed_gross: Decimal | None = None  # provisional: with the percentage addition
    gross_override: Decimal | None = None

    @property
    def lines(self) -> tuple[LineResult, ...]:
        """Worksheet line results, if any."""
        return self.buildup.lines if self.buildup else ()


def price_net(item: Item, rates: Mapping[str, ResourceRate]) -> NetPrice:
    """Price the net side of one item. Raises CalcError naming the item."""
    with guarded(item.item_id):
        try:
            return _price(item, rates)
        except CalcError as exc:
            exc.subject = exc.subject or item.item_id
            raise


def _price(item: Item, rates: Mapping[str, ResourceRate]) -> NetPrice:
    flags: set[Flag] = set()
    if item.omitted:
        flags.add(Flag.OMITTED)
    if item.mode is PricingMode.PROVISIONAL:
        return _provisional(item, flags)
    if item.qty is None:
        flags.add(Flag.NO_QUANTITY)
    buildup = build_up(item.lines, rates, item.divisor, item.item_id) if item.lines else None
    rate, split = _base_rate(item, buildup, flags)
    if item.mode is PricingMode.RATE_ONLY:
        flags.add(Flag.RATE_ONLY)
    gross_override = None
    if (item.rate_override is None) != (item.rate_override_basis is None):
        raise CalcError(CalcCode.BAD_INPUT, "a typed rate needs its basis, and a basis needs a rate")
    if item.rate_override is not None:
        flags.add(Flag.OVERRIDE)
        flags.discard(Flag.UNPRICED)
        if item.rate_override < 0:
            raise CalcError(CalcCode.BAD_INPUT, "a typed rate must not be negative")
        if item.rate_override_basis is OverrideBasis.NET:
            split = _rescale(split, rate, item.rate_override, item.plug_category)
            rate = item.rate_override
        else:
            gross_override = item.rate_override
    return NetPrice(item.item_id, rate, split, frozenset(flags), buildup, gross_override=gross_override)


def _base_rate(item: Item, buildup: BuildUp | None, flags: set[Flag]) -> tuple[Decimal, Split]:
    mode = item.mode
    if mode is PricingMode.WORKSHEET or (mode is PricingMode.RATE_ONLY and buildup is not None):
        if buildup is None:
            flags.add(Flag.UNPRICED)
            return _ZERO, {}
        return buildup.rate, dict(buildup.split)
    if mode in (PricingMode.PLUG, PricingMode.RATE_ONLY):
        rate = _plug(item, flags)
        return rate, ({item.plug_category: rate} if rate else {})
    if mode is PricingMode.SPLIT_PLUG:
        if not item.split_plug or any(v < 0 for v in item.split_plug.values()):
            raise CalcError(CalcCode.BAD_INPUT, "split plug needs rates of zero or more")
        split = {cat: v for cat, v in item.split_plug.items() if v}
        return sum(split.values(), _ZERO), split
    flags.add(Flag.INCLUDED if mode is PricingMode.INCLUDED else Flag.UNPRICED)
    return _ZERO, {}


def _plug(item: Item, flags: set[Flag]) -> Decimal:
    if item.lump_sum is not None:
        if not item.qty:
            raise CalcError(CalcCode.BAD_INPUT, "a lump sum needs a quantity that isn't zero")
        flags.add(Flag.LUMP_SUM)
        return item.lump_sum / item.qty
    if item.plug_rate is None:
        flags.add(Flag.UNPRICED)
        return _ZERO
    if item.plug_rate < 0:
        raise CalcError(CalcCode.BAD_INPUT, "rates must not be negative")
    return item.plug_rate


def _rescale(split: Split, old: Decimal, new: Decimal, fallback: Category) -> Split:
    if old and split:
        factor = new / old
        return {cat: value * factor for cat, value in split.items()}
    return {fallback: new} if new else {}


def _provisional(item: Item, flags: set[Flag]) -> NetPrice:
    if item.sum_kind is None or item.sum_amount is None:
        raise CalcError(CalcCode.BAD_INPUT, "a provisional item needs a sum kind and an amount")
    if item.sum_kind is SumKind.PS and item.addition_pct:
        raise CalcError(CalcCode.BAD_INPUT, "a provisional sum takes no percentage addition")
    if item.addition_pct <= -_HUNDRED:
        raise CalcError(CalcCode.BAD_INPUT, "the addition can't be -100% or less")
    flags.add(Flag.PROVISIONAL)
    gross = item.sum_amount * (_ONE + item.addition_pct / _HUNDRED)
    return NetPrice(item.item_id, None, {}, frozenset(flags), fixed_net=item.sum_amount, fixed_gross=gross)
