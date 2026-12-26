"""Price a project after a command: load the inputs, run the engine, write the changed caches.

Every BOQ, resource, markup and rounding command calls `reprice()` before it returns, inside the same
transaction, so cached rates and totals can never disagree with their inputs (AGENTS invariants 4, 5).
Sprint 1 prices the whole project each time (the engine prices 5,000 items well inside a request; see
tests/engine/test_engine_perf.py); the ripple can replace it later without changing this interface.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any
from uuid import UUID

from shasmi.adapters.db import estimate_repo
from shasmi.core.money import Kind, RoundingMode
from shasmi.engine import (
    Category,
    ComponentLine,
    Estimate,
    FxTable,
    Item,
    ItemResult,
    LineType,
    MarkupKind,
    MarkupRule,
    MarkupSchedule,
    Node,
    NodeTotal,
    NodeType,
    OverrideBasis,
    PricingMode,
    Resource,
    RoundingPolicy,
    SumKind,
    Workbook,
    WorksheetLine,
    compile_formula,
    evaluate,
)
from shasmi.platform.uow import UnitOfWork

__all__ = ["NET_COST_FIELDS", "Priced", "estimate_of", "policy_of", "reprice"]

_ZERO = Decimal(0)
NET_COST_FIELDS = {
    "net_unit_rate": "NET_COST",
    "net_total": "NET_COST",
    "mlps_split": "NET_COST",
    "buildup_rate": "NET_COST",
    "lump_sum_variance": "NET_COST",
}


@dataclass(frozen=True, slots=True)
class Priced:
    """What a reprice changed: item results and node totals by id, and the tender totals."""

    items: dict[str, ItemResult]
    nodes: dict[str, NodeTotal]
    tender: NodeTotal
    policy: RoundingPolicy
    resources: dict[str, Decimal] = field(default_factory=dict)  # complex resource id -> new rate cache
    unallocated_lumps: dict[str, Decimal] = field(default_factory=dict)


def policy_of(project: Mapping[str, Any]) -> RoundingPolicy:
    """The project's rounding policy from its row."""
    return RoundingPolicy(
        rate_dp=project["rounding_rate_dp"],
        amount_dp=project["rounding_amount_dp"],
        round_rate_before_amount=bool(project["round_rate_before_amt"]),
        mode=RoundingMode[str(project["rounding_mode"])],
    )


def _resources(rows: estimate_repo.EstimateRows) -> dict[str, Resource]:
    lines: dict[UUID, list[ComponentLine]] = {}
    for ln in rows.complex_lines:
        lines.setdefault(ln["parent_resource_id"], []).append(
            ComponentLine(ln["child_code"], ln["formula_expr"], ln["wastage_pct"])
        )
    out: dict[str, Resource] = {}
    for r in rows.resources:
        own = tuple(lines.get(r["id"], ()))
        complex_ = r["resource_kind"] == "COMPLEX"
        out[r["resource_code"]] = Resource(
            code=r["resource_code"],
            category=Category(r["category"]),
            unit=r["unit"],
            base_rate=_ZERO if complex_ else r["base_rate"],
            currency=r["currency"],
            lines=own if complex_ else (),
            per=r["per"],
        )
    return out


def _worksheets(rows: estimate_repo.EstimateRows) -> dict[UUID, list[WorksheetLine]]:
    out: dict[UUID, list[WorksheetLine]] = {}
    for w in rows.worksheet_lines:
        out.setdefault(w["boq_item_id"], []).append(
            WorksheetLine(
                line_id=str(w["id"]),
                line_type=LineType(w["line_type"]),
                resource=w["resource_code"],
                formula=w["formula_expr"],
                var_name=w["var_name"],
                wastage_pct=w["wastage_pct"],
                per=w["per"],
            )
        )
    return out


def _item(
    n: Mapping[str, Any],
    splits: Mapping[UUID, dict[Category, Decimal]],
    ws: Mapping[UUID, list[WorksheetLine]],
    codes: Mapping[UUID, Decimal],
) -> Item:
    basis = n["rate_override_basis"]
    item = Item(
        item_id=str(n["id"]),
        parent_id=str(n["parent_id"]),
        qty=n["qty"],
        mode=PricingMode(n["pricing_mode"]),
        plug_rate=n["plug_rate"],
        plug_category=Category(n["plug_category"]),
        lump_sum=n["lump_sum"],
        split_plug=splits.get(n["id"], {}),
        lines=tuple(ws.get(n["id"], ())),
        divisor=n["ra_divisor"],
        rate_override=n["rate_override"],
        rate_override_basis=OverrideBasis(basis) if basis else None,
        sum_kind=SumKind(n["sum_kind"]) if n["sum_kind"] else None,
        sum_amount=n["sum_amount"],
        addition_pct=n["addition_pct"],
        omitted=n["status"] == "OMITTED",
    )
    code_rate = codes.get(n["id"])
    if code_rate is None:
        return item
    # An item on a price code (T10) is priced at the code's rate, like a typed plug rate in its own category.
    return replace(item, mode=PricingMode.PLUG, plug_rate=code_rate, lines=())


def _estimate(project: Mapping[str, Any], rows: estimate_repo.EstimateRows) -> Estimate:
    splits: dict[UUID, dict[Category, Decimal]] = {}
    for sp in rows.split_plugs:
        splits.setdefault(sp["boq_item_id"], {})[Category(sp["category"])] = sp["rate"]
    ws = _worksheets(rows)
    codes = {pc["node_id"]: pc["rate"] for pc in rows.price_codes}
    nodes: dict[str, Node] = {}
    items: dict[str, Item] = {}
    for n in rows.nodes:
        if n["node_type"] == "ITEM":
            items[str(n["id"])] = _item(n, splits, ws, codes)
        else:
            parent = str(n["parent_id"]) if n["parent_id"] else None
            nodes[str(n["id"])] = Node(str(n["id"]), NodeType(n["node_type"]), parent)
    rules = tuple(
        MarkupRule(
            rule_id=str(m["id"]),
            label=m["label"],
            kind=MarkupKind(m["kind"]),
            value=m["value"],
            scope=str(m["scope_node_id"]) if m["scope_node_id"] else None,
            category=Category(m["category"]) if m["category"] else None,
            sort_order=int(m["sort_order"]),
            compound=bool(m["compound"]),
        )
        for m in rows.markups
    )
    fx = FxTable(project["currency"], {f["currency"]: f["rate"] for f in rows.fx})
    return Estimate(nodes, items, _resources(rows), fx, MarkupSchedule(rules), policy_of(project))


def estimate_of(project: Mapping[str, Any], rows: estimate_repo.EstimateRows) -> Estimate:
    """The engine's input for a project from its loaded rows (previews price a changed copy of it)."""
    return _estimate(project, rows)


def _split_json(policy: RoundingPolicy, split: Mapping[Category, Decimal]) -> dict[str, str]:
    return {c.value: format(policy.cache(Kind.RATE, v), "f") for c, v in sorted(split.items()) if v}


def _same_split(cached: object, new: Mapping[str, str]) -> bool:
    if not isinstance(cached, dict):
        return not new
    return {k: Decimal(str(v)) for k, v in cached.items()} == {k: Decimal(v) for k, v in new.items()}


Batch = list[tuple[UUID, dict[str, Any]]]


def _write_items(uow: UnitOfWork, wb: Workbook, rows: estimate_repo.EstimateRows, out: Priced) -> None:
    s, org, p = uow.session, uow.caller.org_id, wb.policy
    items: Batch = []
    nodes: Batch = []
    for n in rows.nodes:
        key = str(n["id"])
        if n["node_type"] == "ITEM":
            r = wb.items[key]
            split = _split_json(p, r.split)
            new: dict[str, Any] = {
                "net_rate": r.net_rate if r.net_rate is not None else _ZERO,
                "gross_rate": r.gross_rate if r.gross_rate is not None else _ZERO,
                "net": r.net_amount,
                "gross": r.gross_amount,
                "split": split,
            }
            moved = (
                n["net_unit_rate"] != new["net_rate"]
                or n["gross_unit_rate"] != new["gross_rate"]
                or n["net_total"] != new["net"]
                or n["gross_total"] != new["gross"]
                or not _same_split(n["mlps_split"], split)
            )
            if moved:
                items.append((n["id"], new))
                out.items[key] = r
        else:
            t = wb.totals.get(key, NodeTotal())
            if n["net_total"] != t.net or n["gross_total"] != t.gross:
                nodes.append((n["id"], {"net": t.net, "gross": t.gross}))
                out.nodes[key] = t
    estimate_repo.write_caches(s, org, "item", items)
    estimate_repo.write_caches(s, org, "node", nodes)


def _write_lines(uow: UnitOfWork, wb: Workbook, rows: estimate_repo.EstimateRows) -> None:
    s, org, p = uow.session, uow.caller.org_id, wb.policy
    computed = {lr.line_id: lr for r in wb.items.values() for lr in r.lines}
    ws: Batch = []
    crl: Batch = []
    for w in rows.worksheet_lines:
        lr = computed.get(str(w["id"]))
        if lr is None:
            continue
        coeff, amount = p.cache(Kind.COEFF, lr.coefficient), p.cache(Kind.RATE, lr.amount)
        if w["coefficient"] != coeff or w["line_amount"] != amount:
            ws.append((w["id"], {"coeff": coeff, "amount": amount}))
    for ln in rows.complex_lines:
        coeff = p.cache(Kind.COEFF, evaluate(compile_formula(ln["formula_expr"])))
        if ln["coefficient"] != coeff:
            crl.append((ln["id"], {"coeff": coeff}))
    estimate_repo.write_caches(s, org, "worksheet_line", ws)
    estimate_repo.write_caches(s, org, "complex_line", crl)


def _write_resources(uow: UnitOfWork, wb: Workbook, rows: estimate_repo.EstimateRows, out: Priced) -> None:
    s, org, p = uow.session, uow.caller.org_id, wb.policy
    batch: Batch = []
    for r in rows.resources:
        rate = wb.rates.get(r["resource_code"])
        if rate is None:
            continue
        complex_ = r["resource_kind"] == "COMPLEX"
        cache = p.cache(Kind.RATE, rate.rate) if complex_ else r["base_rate"]
        if r["base_rate"] != cache or int(r["llc"]) != rate.level:
            batch.append((r["id"], {"rate": cache, "llc": rate.level}))
            if complex_:
                out.resources[str(r["id"])] = cache
    estimate_repo.write_caches(s, org, "resource", batch)


def reprice(uow: UnitOfWork, project: Mapping[str, Any]) -> Priced:
    """Price the project and write every cache column that moved. Raises CalcError (422) on bad input."""
    org, pid = uow.caller.org_id, project["id"]
    rows = estimate_repo.load_estimate(uow.session, org, pid)
    wb = Workbook(_estimate(project, rows))
    out = Priced({}, {}, wb.tender, wb.policy, unallocated_lumps=wb.lump_unallocated())
    _write_resources(uow, wb, rows, out)
    _write_items(uow, wb, rows, out)
    _write_lines(uow, wb, rows)
    if project["net_total"] != wb.tender.net or project["gross_total"] != wb.tender.gross:
        estimate_repo.write_cache(
            uow.session, org, "project", pid, {"net": wb.tender.net, "gross": wb.tender.gross}
        )
    return out


MAX_LISTED = 500  # above this many moved items the response says refetch instead of listing them


def changes_body(priced: Priced, allowed: frozenset[str]) -> dict[str, Any]:
    """The `Changes` response for a reprice, without net cost or margin the caller can't see (RT-07).

    Values are given at the database's scale, so they read exactly as a later GET returns them.
    """
    net, margin = "NET_COST" in allowed, "MARGIN" in allowed
    pol = priced.policy

    def amt(v: Decimal | None) -> str | None:
        return None if v is None else format(pol.cache(Kind.AMOUNT, v), "f")

    def rate(v: Decimal | None) -> str | None:
        return None if v is None else format(pol.cache(Kind.RATE, v), "f")

    refetch = len(priced.items) > MAX_LISTED
    items = []
    for key, r in [] if refetch else sorted(priced.items.items()):
        row: dict[str, Any] = {
            "id": key,
            "gross_unit_rate": rate(r.gross_rate),
            "gross_total": amt(r.gross_amount),
            "flags": sorted(f.value for f in r.flags),
        }
        if net:
            row |= {
                "net_unit_rate": rate(r.net_rate),
                "net_total": amt(r.net_amount),
                "buildup_rate": None if r.buildup_rate is None else rate(pol.rate(r.buildup_rate)),
                "lump_sum_variance": None
                if r.lump_sum_variance is None
                else amt(pol.amount(r.lump_sum_variance)),
            }
        items.append(row)
    nodes = [
        {"id": key, "gross_total": amt(t.gross)} | ({"net_total": amt(t.net)} if net else {})
        for key, t in sorted(priced.nodes.items())
    ]
    tender: dict[str, Any] = {"gross_total": amt(priced.tender.gross), "unpriced": priced.tender.unpriced}
    if net:
        tender["net_total"] = amt(priced.tender.net)
    body: dict[str, Any] = {"items": items, "nodes": nodes, "tender": tender, "refetch": refetch}
    if margin:
        body["unallocated_lumps"] = [
            {"rule_id": k, "amount": format(v, "f")} for k, v in sorted(priced.unallocated_lumps.items())
        ]
    return body
