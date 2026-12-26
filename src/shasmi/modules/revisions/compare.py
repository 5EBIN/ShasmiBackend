"""The deep revision compare (track T1): two frozen estimates, line by line, with the change in the tender
total explained as the exact sum of its causes.

Sides: `base` is the revision or option in the path (the newer side, as in the Sprint 2 diff) and `against`
the one it is compared with (the older side): old_* values come from `against`, new_* from `base`, and
sum(by_cause) == base_total - against_total to the last decimal.

How an item's change is split (gross, the tendered money everyone may see):
* ADDED / REMOVED: the item's whole amount.
* STATUS: an item omitted or reinstated: its whole change.
* QUANTITY and RATE, when both sides are qty x rate under the project's rounding policy: the usual
  volume and price variance split (CIMA; AccountingTools, "sales volume variance" and "selling price
  variance"): quantity effect = (new qty - old qty) x old rate, rate effect = (new rate - old rate) x new
  qty, each rounded with the policy's amount rule; ROUNDING is what is left of the item's change, so the
  item still adds up exactly.
* AMOUNT: any other change of an item's amount (a provisional or lump sum, or a side that isn't qty x rate).
* OTHER: the tender totals' change not carried by items (zero while the tender sum is the sum of items).

Build-up and resource lines carry net cost: their rates and effects are left out for a caller without
cost.net.read. Their effect is the change in net cost they carry (build-up line: line rate x item qty;
resource: rate x project demand), rounded with the amount rule; it explains where cost moved, and the
tender total is still explained by `by_cause`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from shasmi.engine.rounding import RoundingPolicy

__all__ = ["CAUSES", "Compared", "compare_buildups", "compare_items", "compare_resources"]

CAUSES = ("ADDED", "REMOVED", "QUANTITY", "RATE", "STATUS", "AMOUNT", "ROUNDING", "OTHER")
_ZERO = Decimal(0)
_ITEM_FIELDS = ("ref_code", "description", "unit", "status", "pricing_mode", "parent_id", "qty",
                "gross_unit_rate", "gross_total")  # fmt: skip
_WIRE = {"parent_id": "parent"}  # field names as the Sprint 2 diff reports them
_LINE_FIELDS = ("line_type", "resource_id", "resource_code", "var_name", "label", "formula_expr",
                "coefficient", "wastage_pct", "per", "line_amount")  # fmt: skip
_RES_FIELDS = ("resource_code", "resource_kind", "category", "description", "unit", "currency", "per",
               "base_rate", "net_qty")  # fmt: skip
_NET = {"line_amount", "base_rate"}  # net cost fields of build-up and resource lines


@dataclass(frozen=True, slots=True)
class Compared:
    """One scope compared: the differing lines (wire dicts, by money impact) and the causes of the change."""

    lines: list[dict[str, Any]]
    by_cause: dict[str, Decimal]


def _num(v: Any) -> Decimal | None:
    return None if v is None else Decimal(v)


def _changed(old: Mapping[str, Any], new: Mapping[str, Any], fields: Iterable[str]) -> list[str]:
    out = []
    for f in fields:
        a, b = old.get(f), new.get(f)
        if isinstance(a, Decimal) or isinstance(b, Decimal):
            a, b = _num(a), _num(b)
        if a != b:
            out.append(_WIRE.get(f, f))
    return out


def _amount(row: Mapping[str, Any] | None) -> Decimal:
    return _ZERO if row is None else Decimal(row["gross_total"])


def _is_extended(row: Mapping[str, Any], policy: RoundingPolicy) -> bool:
    q, r = row["qty"], row["gross_unit_rate"]
    return q is not None and policy.extend(Decimal(q), Decimal(r)) == Decimal(row["gross_total"])


def _split(old: Mapping[str, Any], new: Mapping[str, Any], policy: RoundingPolicy) -> dict[str, Decimal]:
    """The causes of one item's change (both sides present); the parts add up to the change exactly."""
    delta = _amount(new) - _amount(old)
    if delta == 0:
        return {}
    if old["status"] != new["status"]:
        return {"STATUS": delta}
    if not (_is_extended(old, policy) and _is_extended(new, policy)):
        return {"AMOUNT": delta}
    oq, nq = Decimal(old["qty"]), Decimal(new["qty"])
    o_rate, n_rate = (
        policy.rate(Decimal(old["gross_unit_rate"])),
        policy.rate(Decimal(new["gross_unit_rate"])),
    )
    if not policy.round_rate_before_amount:
        o_rate, n_rate = Decimal(old["gross_unit_rate"]), Decimal(new["gross_unit_rate"])
    qty = policy.amount((nq - oq) * o_rate)
    rate = policy.amount((n_rate - o_rate) * nq)
    return {"QUANTITY": qty, "RATE": rate, "ROUNDING": delta - qty - rate}


def _add(into: dict[str, Decimal], parts: Mapping[str, Decimal]) -> None:
    for k, v in parts.items():
        into[k] = into.get(k, _ZERO) + v


def _order(lines: list[tuple[int, dict[str, Any]]]) -> list[dict[str, Any]]:
    """By money impact (largest change first), then tree order; lines without an effect keep tree order."""

    def key(pair: tuple[int, dict[str, Any]]) -> tuple[int, Decimal, int]:
        pos, line = pair
        eff = line.get("effect")
        return (0, -abs(Decimal(eff)), pos) if eff is not None else (1, _ZERO, pos)

    return [line for _, line in sorted(lines, key=key)]


_Pair = tuple[Mapping[str, Any] | None, Mapping[str, Any] | None]
_Cost = Callable[[Mapping[str, Any] | None], Decimal]


def _pair[K](
    old: Sequence[Mapping[str, Any]], new: Sequence[Mapping[str, Any]], key: Callable[[Mapping[str, Any]], K]
) -> list[_Pair]:
    """Rows matched by key: the new side's order first, then rows only on the old side in its order."""
    olds = {key(r): r for r in old}
    news = {key(r) for r in new}
    pairs: list[_Pair] = [(olds.get(key(r)), r) for r in new]
    pairs += [(r, None) for r in old if key(r) not in news]
    return pairs


def compare_items(
    old: Sequence[Mapping[str, Any]],
    new: Sequence[Mapping[str, Any]],
    totals: tuple[Decimal, Decimal],
    policy: RoundingPolicy,
) -> Compared:
    """BOQ items of `against` (old) and `base` (new); totals = (against_total, base_total)."""
    by_cause = dict.fromkeys(CAUSES, _ZERO)
    lines: list[tuple[int, dict[str, Any]]] = []
    for pos, (o, n) in enumerate(_pair(old, new, lambda r: r["node_id"])):
        fields: list[str] = []
        if o is None:
            change, parts = "ADDED", {"ADDED": _amount(n)}
        elif n is None:
            change, parts = "REMOVED", {"REMOVED": -_amount(o)}
        else:
            fields = _changed(o, n, _ITEM_FIELDS)
            if not fields:
                continue
            change, parts = "CHANGED", _split(o, n, policy)
        _add(by_cause, parts)
        either = n if n is not None else o
        assert either is not None
        line: dict[str, Any] = {"scope": "BOQ", "key": either["ref_code"] or str(either["node_id"]),
                                "node_id": either["node_id"], "change": change, "fields": fields,
                                "effect": _amount(n) - _amount(o)}  # fmt: skip
        for side, row in (("old", o), ("new", n)):
            if row is not None:
                line[f"{side}_qty"] = row["qty"]
                line[f"{side}_rate"] = row["gross_unit_rate"]
        lines.append((pos, line))
    against_total, base_total = totals
    by_cause["OTHER"] = base_total - against_total - sum(by_cause.values(), _ZERO)
    return Compared(_order(lines), by_cause)


def _detail(
    scope: str,
    pairs: list[_Pair],
    fields: tuple[str, ...],
    describe: Callable[[Mapping[str, Any]], dict[str, Any]],
    cost: _Cost | None,
) -> list[dict[str, Any]]:
    net = cost is not None
    lines: list[tuple[int, dict[str, Any]]] = []
    for pos, (o, n) in enumerate(pairs):
        if o is None or n is None:
            change, changed = ("ADDED" if o is None else "REMOVED"), []
        else:
            changed = [f for f in _changed(o, n, fields) if net or f not in _NET]
            if not changed:
                continue
            change = "CHANGED"
        either = n if n is not None else o
        assert either is not None
        line = {"scope": scope, "change": change, "fields": changed} | describe(either)
        if cost is not None:
            line["effect"] = cost(n) - cost(o)
        for side, row in (("old", o), ("new", n)):
            if row is not None:
                line |= _values(side, row, scope, net)
        lines.append((pos, line))
    return _order(lines)


def _coster(
    scope: str, policy: RoundingPolicy, net: bool
) -> Callable[[Mapping[str, Any] | None], Decimal] | None:
    """The net cost a line carries (None without cost.net.read): line rate x item qty, or rate x demand."""
    if not net:
        return None

    def cost(row: Mapping[str, Any] | None) -> Decimal:
        if row is None:
            return _ZERO
        if scope == "BUILDUPS":
            qty = _num(row["qty"])
            return _ZERO if qty is None else policy.amount(Decimal(row["line_amount"]) * qty)
        return policy.amount(Decimal(row["base_rate"]) * Decimal(row["net_qty"]))

    return cost


def _values(side: str, row: Mapping[str, Any], scope: str, net: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if scope == "RESOURCES":
        out[f"{side}_qty"] = row["net_qty"]
        if net:
            out[f"{side}_rate"] = row["base_rate"]
    elif net:
        out[f"{side}_rate"] = row["line_amount"]
    return out


def _line_key(r: Mapping[str, Any]) -> dict[str, Any]:
    what = r["resource_code"] or r["var_name"] or r["label"] or r["line_type"]
    item = r["ref_code"] or str(r["item_node_id"])
    return {"key": f"{item} / {what}", "node_id": r["item_node_id"], "resource_id": r["resource_id"]}


def compare_buildups(
    old: Sequence[Mapping[str, Any]], new: Sequence[Mapping[str, Any]], policy: RoundingPolicy, *, net: bool
) -> list[dict[str, Any]]:
    """Rate build-up lines of `against` (old) and `base` (new), matched by worksheet line."""
    pairs = _pair(old, new, lambda r: r["line_id"])
    return _detail("BUILDUPS", pairs, _LINE_FIELDS, _line_key, _coster("BUILDUPS", policy, net))


def compare_resources(
    old: Sequence[Mapping[str, Any]], new: Sequence[Mapping[str, Any]], policy: RoundingPolicy, *, net: bool
) -> list[dict[str, Any]]:
    """Project resources of `against` (old) and `base` (new), matched by resource."""
    pairs = _pair(old, new, lambda r: r["resource_id"])

    def describe(r: Mapping[str, Any]) -> dict[str, Any]:
        rid: UUID = r["resource_id"]
        return {"key": r["resource_code"], "resource_id": rid}

    return _detail("RESOURCES", pairs, _RES_FIELDS, describe, _coster("RESOURCES", policy, net))
