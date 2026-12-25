"""Reads that price build-ups without writing: the drawer preview and the project's rate-analysis list.

Both run the engine on the project as it is (the preview swaps in the proposed lines for one item), so
the numbers are exactly what saving would give. Build-ups are net cost: both need cost.net.read.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo, estimate_repo, library_repo, project_repo
from shasmi.core.money import Kind
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.engine import LineType, Workbook, WorksheetLine, build_up
from shasmi.engine.rounding import RoundingPolicy
from shasmi.modules.boq.pricing import estimate_of
from shasmi.modules.ra.schemas import Simulate
from shasmi.platform.http import Authorized

__all__ = ["rate_analyses", "simulate"]

_ZERO, _ONE = Decimal(0), Decimal(1)


def _project(auth: Authorized, project: UUID) -> dict[str, Any]:
    auth.uow.require("cost.net.read", auth.resource)
    row = project_repo.project_get(auth.uow.session, auth.uow.caller.org_id, project)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return row


def _rate(pol: RoundingPolicy, v: Any) -> str | None:
    return None if v is None else format(pol.cache(Kind.RATE, pol.rate(v)), "f")


def simulate(auth: Authorized, project_id: UUID, node_id: UUID, body: Simulate) -> dict[str, Any]:
    """Price `body.lines` as the item's worksheet without saving: each line, the build-up and item rates."""
    s, org = auth.uow.session, auth.uow.caller.org_id
    project = _project(auth, project_id)
    node = boq_repo.node_get(s, org, project_id, node_id)
    if node is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if node["node_type"] != "ITEM":
        raise ShasmiError(ProblemType.VALIDATION, "Only items have a worksheet")
    rows = estimate_repo.load_estimate(s, org, project_id)
    codes = {r["id"]: r["resource_code"] for r in rows.resources}
    lines = []
    for i, ln in enumerate(body.lines):
        if ln.resource_id is not None and ln.resource_id not in codes:
            raise ShasmiError(
                ProblemType.VALIDATION, "resource_id is not a resource of this project", f"line {i}"
            )
        res = codes.get(ln.resource_id) if ln.resource_id is not None else None
        lines.append(
            WorksheetLine(
                line_id=f"sim{i}", line_type=LineType(ln.line_type), resource=res, formula=ln.formula_expr,
                var_name=ln.var_name, wastage_pct=ln.wastage_pct or _ZERO, per=ln.per or _ONE,
            )
        )  # fmt: skip
    est = estimate_of(project, rows)
    key = str(node_id)
    items = dict(est.items) | {key: replace(est.items[key], lines=tuple(lines))}
    wb = Workbook(replace(est, items=items))
    r, pol = wb.items[key], wb.policy
    bu = build_up(tuple(lines), wb.rates, items[key].divisor, key)
    sim = [
        {"index": i, "coefficient": format(pol.cache(Kind.COEFF, lr.coefficient), "f"),
         "line_amount": format(pol.cache(Kind.RATE, lr.amount), "f")}
        for i, lr in enumerate(bu.lines)
    ]  # fmt: skip
    return {
        "lines": sim,
        "buildup_rate": _rate(pol, bu.rate),
        "net_unit_rate": None if r.net_rate is None else format(pol.cache(Kind.RATE, r.net_rate), "f"),
        "gross_unit_rate": None if r.gross_rate is None else format(pol.cache(Kind.RATE, r.gross_rate), "f"),
        "gross_total": format(pol.cache(Kind.AMOUNT, r.gross_amount), "f"),
    }


def rate_analyses(auth: Authorized, project_id: UUID, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """Items with a build-up, in tree order, with their line count and build-up rate."""
    s, org = auth.uow.session, auth.uow.caller.org_id
    project = _project(auth, project_id)
    page = library_repo.rate_analysis_items(s, org, project_id, limit=limit, offset=offset)
    if not page:
        return []
    est = estimate_of(project, estimate_repo.load_estimate(s, org, project_id))
    wb = Workbook(est)
    out = []
    for row in page:
        key = str(row["node_id"])
        item = est.items[key]
        rate = build_up(item.lines, wb.rates, item.divisor, key).rate
        out.append(dict(row) | {"node_id": key, "buildup_rate": _rate(wb.policy, rate)})
    return out
