"""SQL for pricing a project: load every engine input, write back the engine's cache columns.

Only live rows (deleted_at IS NULL) are priced. Cache columns are written only when their value moved,
so a command's UPDATEs are exactly its changed outputs (AGENTS invariant 4).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows

__all__ = ["CacheKind", "EstimateRows", "load_estimate", "write_cache", "write_caches"]

_NODES = text("""
SELECT id, parent_id, node_type, qty, pricing_mode, plug_rate, plug_category, lump_sum, rate_override,
       rate_override_basis, sum_kind, sum_amount, addition_pct, ra_divisor, status,
       net_unit_rate, gross_unit_rate, net_total, gross_total, mlps_split
  FROM shasmi.boq_nodes WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_SPLIT = text("""
SELECT s.boq_item_id, s.category, s.rate FROM shasmi.split_plug_lines s
  JOIN shasmi.boq_nodes n ON n.id = s.boq_item_id AND n.org_id = s.org_id
 WHERE s.org_id = :org AND n.project_id = :project AND s.deleted_at IS NULL AND n.deleted_at IS NULL
""")
_LINES = text("""
SELECT w.id, w.boq_item_id, w.sort_key, w.line_type, r.resource_code, w.var_name, w.formula_expr,
       w.wastage_pct, w.per, w.coefficient, w.line_amount
  FROM shasmi.boq_worksheet_lines w
  LEFT JOIN shasmi.project_resources r ON r.id = w.resource_id AND r.org_id = w.org_id
 WHERE w.org_id = :org AND w.project_id = :project AND w.deleted_at IS NULL
 ORDER BY w.boq_item_id, w.sort_key
""")
_RESOURCES = text("""
SELECT id, resource_code, resource_kind, category, unit, base_rate, currency, per, llc
  FROM shasmi.project_resources WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_COMPLEX = text("""
SELECT l.id, l.parent_resource_id, c.resource_code AS child_code, l.formula_expr, l.wastage_pct,
       l.coefficient, l.sort_key
  FROM shasmi.complex_resource_lines l
  JOIN shasmi.project_resources c ON c.id = l.child_resource_id AND c.org_id = l.org_id
 WHERE l.org_id = :org AND l.project_id = :project AND l.deleted_at IS NULL
 ORDER BY l.parent_resource_id, l.sort_key
""")
_FX = text("""
SELECT currency, rate FROM shasmi.project_fx_rates
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_MARKUPS = text("""
SELECT id, scope_node_id, category, kind, value, label, sort_order, compound FROM shasmi.markup_rules
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_PRICE_CODES = text("""
SELECT i.node_id, p.rate FROM shasmi.price_code_items i
  JOIN shasmi.price_codes p ON p.id = i.price_code_id AND p.org_id = i.org_id AND p.deleted_at IS NULL
 WHERE i.org_id = :org AND i.project_id = :project AND i.deleted_at IS NULL
""")
_ITEM_CACHE = text("""
UPDATE shasmi.boq_nodes SET net_unit_rate = :net_rate, gross_unit_rate = :gross_rate, net_total = :net,
       gross_total = :gross, mlps_split = CAST(:split AS jsonb)
 WHERE id = :id AND org_id = :org
""")
_NODE_TOTALS = text(
    "UPDATE shasmi.boq_nodes SET net_total = :net, gross_total = :gross WHERE id = :id AND org_id = :org"
)
_PROJECT_TOTALS = text(
    "UPDATE shasmi.projects SET net_total = :net, gross_total = :gross WHERE id = :id AND org_id = :org"
)
_RESOURCE_CACHE = text(
    "UPDATE shasmi.project_resources SET base_rate = :rate, llc = :llc WHERE id = :id AND org_id = :org"
)
_WS_CACHE = text("""
UPDATE shasmi.boq_worksheet_lines SET coefficient = :coeff, line_amount = :amount
 WHERE id = :id AND org_id = :org
""")
_CRL_CACHE = text(
    "UPDATE shasmi.complex_resource_lines SET coefficient = :coeff WHERE id = :id AND org_id = :org"
)


class EstimateRows:
    """Every live input row of one project, as dicts."""

    def __init__(self, s: Session, org: UUID, project: UUID) -> None:
        """Run the loading queries (inside the command's transaction)."""
        p = {"org": org, "project": project}
        self.nodes = all_rows(s, _NODES, p)
        self.split_plugs = all_rows(s, _SPLIT, p)
        self.worksheet_lines = all_rows(s, _LINES, p)
        self.resources = all_rows(s, _RESOURCES, p)
        self.complex_lines = all_rows(s, _COMPLEX, p)
        self.fx = all_rows(s, _FX, p)
        self.markups = all_rows(s, _MARKUPS, p)
        self.price_codes = all_rows(s, _PRICE_CODES, p)  # items on a price code take its rate (T10)


def load_estimate(s: Session, org: UUID, project: UUID) -> EstimateRows:
    """All pricing inputs of a project."""
    return EstimateRows(s, org, project)


_CACHES = {
    "item": _ITEM_CACHE,
    "node": _NODE_TOTALS,
    "project": _PROJECT_TOTALS,
    "resource": _RESOURCE_CACHE,
    "worksheet_line": _WS_CACHE,
    "complex_line": _CRL_CACHE,
}
CacheKind = Literal["item", "node", "project", "resource", "worksheet_line", "complex_line"]


def write_cache(s: Session, org: UUID, kind: CacheKind, row_id: UUID, values: Mapping[str, Any]) -> None:
    """Write one row's engine-owned cache columns.

    item: net_rate, gross_rate, net, gross, split ({category: decimal string}); node and project: net,
    gross; resource: rate, llc; worksheet_line: coeff, amount; complex_line: coeff.
    """
    params = dict(values) | {"id": row_id, "org": org}
    if kind == "item":
        params["split"] = json.dumps(values["split"], sort_keys=True)
    s.execute(_CACHES[kind], params)


# Set-based form of the cache writes: one UPDATE ... FROM unnest(...) per kind, whatever the row count
# (a first pricing of a 10,000-line BOQ moves every row; one statement per row costs a round trip each).
_BULK = {
    "item": text("""
UPDATE shasmi.boq_nodes t SET net_unit_rate = v.net_rate, gross_unit_rate = v.gross_rate, net_total = v.net,
       gross_total = v.gross, mlps_split = CAST(v.split AS jsonb)
  FROM unnest(CAST(:ids AS uuid[]), CAST(:net_rate AS numeric[]), CAST(:gross_rate AS numeric[]),
              CAST(:net AS numeric[]), CAST(:gross AS numeric[]), CAST(:split AS text[]))
       AS v(id, net_rate, gross_rate, net, gross, split)
 WHERE t.id = v.id AND t.org_id = :org
"""),
    "node": text("""
UPDATE shasmi.boq_nodes t SET net_total = v.net, gross_total = v.gross
  FROM unnest(CAST(:ids AS uuid[]), CAST(:net AS numeric[]), CAST(:gross AS numeric[])) AS v(id, net, gross)
 WHERE t.id = v.id AND t.org_id = :org
"""),
    "resource": text("""
UPDATE shasmi.project_resources t SET base_rate = v.rate, llc = v.llc
  FROM unnest(CAST(:ids AS uuid[]), CAST(:rate AS numeric[]), CAST(:llc AS int[])) AS v(id, rate, llc)
 WHERE t.id = v.id AND t.org_id = :org
"""),
    "worksheet_line": text("""
UPDATE shasmi.boq_worksheet_lines t SET coefficient = v.coeff, line_amount = v.amount
  FROM unnest(CAST(:ids AS uuid[]), CAST(:coeff AS numeric[]), CAST(:amount AS numeric[]))
       AS v(id, coeff, amount)
 WHERE t.id = v.id AND t.org_id = :org
"""),
    "complex_line": text("""
UPDATE shasmi.complex_resource_lines t SET coefficient = v.coeff
  FROM unnest(CAST(:ids AS uuid[]), CAST(:coeff AS numeric[])) AS v(id, coeff)
 WHERE t.id = v.id AND t.org_id = :org
"""),
}
_BULK_KEYS = {
    "item": ("net_rate", "gross_rate", "net", "gross", "split"),
    "node": ("net", "gross"),
    "resource": ("rate", "llc"),
    "worksheet_line": ("coeff", "amount"),
    "complex_line": ("coeff",),
}


def write_caches(
    s: Session, org: UUID, kind: CacheKind, rows: Sequence[tuple[UUID, Mapping[str, Any]]]
) -> None:
    """write_cache() for many rows of one kind in one statement (values as write_cache takes them)."""
    if not rows:
        return
    if kind == "project":
        for row_id, values in rows:
            write_cache(s, org, kind, row_id, values)
        return
    params: dict[str, Any] = {"org": org, "ids": [r for r, _ in rows]}
    for key in _BULK_KEYS[kind]:
        params[key] = [json.dumps(v[key], sort_keys=True) if key == "split" else v[key] for _, v in rows]
    s.execute(_BULK[kind], params)
