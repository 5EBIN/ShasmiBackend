"""SQL for the BOQ tree (boq_nodes, split_plug_lines) and the markup schedule (markup_rules).

Rows are tombstoned, never deleted (the app login has no DELETE on synced tables). Sibling order uses
fractional sort keys, unique per parent among live and removed rows alike (boq_sibling_order).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row

__all__ = [
    "markup_get",
    "markup_insert",
    "markup_list",
    "markup_tombstone",
    "markup_tombstone_scoped",
    "markup_update",
    "node_get",
    "node_insert",
    "node_live_ids_under",
    "node_lock",
    "node_move",
    "node_set_pricing",
    "node_set_qty",
    "node_set_structure",
    "node_tombstone_subtree",
    "node_tree",
    "sibling_keys",
    "split_plug_replace",
]

_NODE_GET = text("""
SELECT n.id, n.parent_id, n.node_type, n.sort_key, n.ref_code, n.description, n.unit, n.qty, n.qty_source,
       n.pricing_mode, n.plug_rate, n.plug_category, n.lump_sum, n.rate_override, n.rate_override_basis,
       n.sum_kind, n.sum_amount, n.addition_pct, n.ra_divisor, n.status, n.version, n.path::text AS path,
       n.net_unit_rate, n.gross_unit_rate, n.net_total, n.gross_total, n.mlps_split,
       (SELECT jsonb_object_agg(sp.category, sp.rate::text) FROM shasmi.split_plug_lines sp
         WHERE sp.boq_item_id = n.id AND sp.org_id = n.org_id AND sp.deleted_at IS NULL) AS split_plug
  FROM shasmi.boq_nodes n
 WHERE n.id = :id AND n.org_id = :org AND n.project_id = :project AND n.deleted_at IS NULL
""")
_NODE_LOCK = text("""
SELECT id, parent_id, node_type, sort_key, path::text AS path, ref_code, description, unit, qty, qty_source,
       pricing_mode, plug_rate, plug_category, lump_sum, rate_override, rate_override_basis, sum_kind,
       sum_amount,
       addition_pct, ra_divisor, status, version
  FROM shasmi.boq_nodes
 WHERE id = :id AND org_id = :org AND project_id = :project AND deleted_at IS NULL FOR UPDATE
""")
_TREE = text("""
WITH RECURSIVE t AS (
  SELECT r.id, ARRAY[r.sort_key COLLATE "C"] AS ord FROM shasmi.boq_nodes r
   WHERE r.org_id = :org AND r.project_id = :project AND r.parent_id IS NULL AND r.deleted_at IS NULL
  UNION ALL
  SELECT c.id, t.ord || (c.sort_key COLLATE "C") FROM shasmi.boq_nodes c JOIN t ON c.parent_id = t.id
   WHERE c.org_id = :org AND c.project_id = :project AND c.deleted_at IS NULL
)

SELECT n.id, n.parent_id, n.node_type, n.sort_key, n.ref_code, n.description, n.unit, n.qty, n.qty_source,
       n.pricing_mode, n.plug_rate, n.plug_category, n.lump_sum, n.rate_override, n.rate_override_basis,
       n.sum_kind, n.sum_amount, n.addition_pct, n.ra_divisor, n.status, n.version, n.path::text AS path,
       n.net_unit_rate, n.gross_unit_rate, n.net_total, n.gross_total, n.mlps_split,
       (SELECT jsonb_object_agg(sp.category, sp.rate::text) FROM shasmi.split_plug_lines sp
         WHERE sp.boq_item_id = n.id AND sp.org_id = n.org_id AND sp.deleted_at IS NULL) AS split_plug
  FROM shasmi.boq_nodes n
  JOIN t ON t.id = n.id
 ORDER BY t.ord LIMIT :limit OFFSET :offset
""")
_SIBLINGS = text("""
SELECT id, sort_key, deleted_at IS NULL AS live FROM shasmi.boq_nodes
 WHERE org_id = :org AND project_id = :project AND parent_id IS NOT DISTINCT FROM :parent
 ORDER BY sort_key COLLATE "C"
""")
_NODE_INSERT = text("""
INSERT INTO shasmi.boq_nodes (id, org_id, project_id, parent_id, path, sort_key, node_type, ref_code,
       description,
       unit, qty)
VALUES (:id, :org, :project, :parent, CAST(:path AS extensions.ltree), :sort_key, :node_type, :ref_code,
        :description, :unit, :qty)
""")
_SET_STRUCTURE = text("""
UPDATE shasmi.boq_nodes SET description = :description, ref_code = :ref_code, unit = :unit, status = :status,
       version = version + 1 WHERE id = :id AND org_id = :org
""")
_SET_QTY = text("""
UPDATE shasmi.boq_nodes SET qty = :qty, qty_source = :qty_source, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_SET_PRICING = text("""
UPDATE shasmi.boq_nodes SET pricing_mode = :pricing_mode, plug_rate = :plug_rate,
       plug_category = :plug_category,
       lump_sum = :lump_sum, rate_override = :rate_override, rate_override_basis = :rate_override_basis,
       sum_kind = :sum_kind, sum_amount = :sum_amount, addition_pct = :addition_pct, ra_divisor = :ra_divisor,
       version = version + 1
 WHERE id = :id AND org_id = :org
""")
_MOVE_ROW = text("""
UPDATE shasmi.boq_nodes SET parent_id = :parent, sort_key = :sort_key, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_MOVE_PATHS = text("""
UPDATE shasmi.boq_nodes
   SET path = CASE WHEN extensions.nlevel(path) = :depth THEN CAST(:new AS extensions.ltree)
              ELSE CAST(:new AS extensions.ltree) OPERATOR(extensions.||) extensions.subpath(path, :depth)
              END
 WHERE org_id = :org AND project_id = :project AND path OPERATOR(extensions.<@) CAST(:old AS extensions.ltree)
""")
_LIVE_UNDER = text("""
SELECT id FROM shasmi.boq_nodes WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
   AND path OPERATOR(extensions.<@) CAST(:path AS extensions.ltree)
""")
_TOMB_SUBTREE = text("""
UPDATE shasmi.boq_nodes SET deleted_at = :at, version = version + 1
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
   AND path OPERATOR(extensions.<@) CAST(:path AS extensions.ltree)
RETURNING id
""")
_TOMB_LINES = text("""
UPDATE shasmi.boq_worksheet_lines SET deleted_at = :at, version = version + 1
 WHERE org_id = :org AND boq_item_id = ANY(:ids) AND deleted_at IS NULL
""")
_TOMB_SPLITS = text("""
UPDATE shasmi.split_plug_lines SET deleted_at = :at
 WHERE org_id = :org AND boq_item_id = ANY(:ids) AND deleted_at IS NULL
""")
_SPLIT_UPSERT = text("""
INSERT INTO shasmi.split_plug_lines (boq_item_id, category, rate, org_id) VALUES (:item, :category,
       :rate, :org)
ON CONFLICT (boq_item_id, category) DO UPDATE SET rate = EXCLUDED.rate, deleted_at = NULL
""")
_SPLIT_DROP = text("""
UPDATE shasmi.split_plug_lines SET deleted_at = :at
 WHERE org_id = :org AND boq_item_id = :item AND deleted_at IS NULL AND NOT (category = ANY(:keep))
""")
_MARKUP_LIST = text("""
SELECT id, label, kind, value, scope_node_id, category, sort_order, compound, version FROM shasmi.markup_rules
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL ORDER BY sort_order, label, id
""")
_MARKUP_LOCK = text("""
SELECT id, label, kind, value, scope_node_id, category, sort_order, compound, version FROM shasmi.markup_rules
 WHERE id = :id AND org_id = :org AND project_id = :project AND deleted_at IS NULL FOR UPDATE
""")
_MARKUP_INSERT = text("""
INSERT INTO shasmi.markup_rules (id, org_id, project_id, scope_node_id, category, kind, value, label,
       sort_order,
       compound)
VALUES (:id, :org, :project, :scope_node_id, :category, :kind, :value, :label, :sort_order, :compound)
""")
_MARKUP_UPDATE = text("""
UPDATE shasmi.markup_rules SET label = :label, value = :value, category = :category, sort_order = :sort_order,
       compound = :compound, version = version + 1 WHERE id = :id AND org_id = :org
""")
_MARKUP_TOMB = text("""
UPDATE shasmi.markup_rules SET deleted_at = :at, version = version + 1 WHERE id = :id AND org_id = :org
""")
_MARKUP_TOMB_SCOPED = text("""
UPDATE shasmi.markup_rules SET deleted_at = :at, version = version + 1
 WHERE org_id = :org AND scope_node_id = ANY(:ids) AND deleted_at IS NULL RETURNING id
""")


def node_get(s: Session, org: UUID, project: UUID, node: UUID) -> dict[str, Any] | None:
    """A live node of the project, with its split plug rates."""
    return first_row(s, _NODE_GET, {"id": node, "org": org, "project": project})


def node_lock(s: Session, org: UUID, project: UUID, node: UUID) -> dict[str, Any] | None:
    """A live node of the project, locked for update."""
    return first_row(s, _NODE_LOCK, {"id": node, "org": org, "project": project})


# registry-allow-duplicate: same shape as other paged reads, different query
def node_tree(s: Session, org: UUID, project: UUID, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """Live nodes in tree order, one page."""
    return all_rows(s, _TREE, {"org": org, "project": project, "limit": limit, "offset": offset})


def sibling_keys(s: Session, org: UUID, project: UUID, parent: UUID | None) -> list[dict[str, Any]]:
    """Every child of `parent` (live and removed) with its sort key, in key order."""
    return all_rows(s, _SIBLINGS, {"org": org, "project": project, "parent": parent})


def node_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Insert a node."""
    s.execute(_NODE_INSERT, row)


def node_set_structure(s: Session, org: UUID, node: UUID, v: Mapping[str, Any]) -> None:
    """Write description, ref code, unit and status."""
    s.execute(
        _SET_STRUCTURE,
        {k: v[k] for k in ("description", "ref_code", "unit", "status")} | {"id": node, "org": org},
    )


def node_set_qty(s: Session, org: UUID, node: UUID, v: Mapping[str, Any]) -> None:
    """Write quantity and its source."""
    s.execute(_SET_QTY, {"qty": v["qty"], "qty_source": v["qty_source"], "id": node, "org": org})


PRICING_COLUMNS = (
    "pricing_mode", "plug_rate", "plug_category", "lump_sum", "rate_override", "rate_override_basis",
    "sum_kind", "sum_amount", "addition_pct", "ra_divisor",
)  # fmt: skip


def node_set_pricing(s: Session, org: UUID, node: UUID, v: Mapping[str, Any]) -> None:
    """Write every pricing input column."""
    s.execute(_SET_PRICING, {k: v[k] for k in PRICING_COLUMNS} | {"id": node, "org": org})


def node_move(s: Session, org: UUID, project: UUID, node: UUID, to: Mapping[str, Any]) -> None:
    """Re-parent and re-order a node, rewrite its subtree's paths (`to`: parent, sort_key, old/new path)."""
    s.execute(_MOVE_ROW, {"id": node, "org": org, "parent": to["parent"], "sort_key": to["sort_key"]})
    old = str(to["old_path"])
    depth = old.count(".") + 1
    s.execute(
        _MOVE_PATHS, {"org": org, "project": project, "new": to["new_path"], "old": old, "depth": depth}
    )


def node_live_ids_under(s: Session, org: UUID, project: UUID, path: str) -> list[UUID]:
    """Ids of the live nodes at or below `path`."""
    return [r.id for r in s.execute(_LIVE_UNDER, {"org": org, "project": project, "path": path}).all()]


def node_tombstone_subtree(s: Session, org: UUID, project: UUID, path: str, at: datetime) -> list[UUID]:
    """Remove a node, everything under it, their worksheet lines and split plugs; returns the node ids."""
    ids = [r.id for r in s.execute(_TOMB_SUBTREE, {"org": org, "project": project, "path": path, "at": at})]
    if ids:
        s.execute(_TOMB_LINES, {"org": org, "ids": ids, "at": at})
        s.execute(_TOMB_SPLITS, {"org": org, "ids": ids, "at": at})
    return ids


def split_plug_replace(s: Session, org: UUID, item: UUID, rates: Mapping[str, Any], at: datetime) -> None:
    """Make the item's live split plug rates exactly `rates` (category -> rate)."""
    for category, rate in sorted(rates.items()):
        s.execute(_SPLIT_UPSERT, {"item": item, "category": category, "rate": rate, "org": org})
    s.execute(_SPLIT_DROP, {"org": org, "item": item, "keep": sorted(rates), "at": at})


def markup_list(s: Session, org: UUID, project: UUID) -> list[dict[str, Any]]:
    """Live markup rules of a project."""
    return all_rows(s, _MARKUP_LIST, {"org": org, "project": project})


def markup_get(s: Session, org: UUID, project: UUID, rule: UUID) -> dict[str, Any] | None:
    """One live markup rule, locked."""
    return first_row(s, _MARKUP_LOCK, {"id": rule, "org": org, "project": project})


def markup_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Insert a markup rule."""
    s.execute(_MARKUP_INSERT, row)


def markup_update(s: Session, org: UUID, rule: UUID, v: Mapping[str, Any]) -> None:
    """Write a rule's label, value, category, order and compound switch."""
    keys = ("label", "value", "category", "sort_order", "compound")
    s.execute(_MARKUP_UPDATE, {k: v[k] for k in keys} | {"id": rule, "org": org})


def markup_tombstone(s: Session, org: UUID, rule: UUID, at: datetime) -> None:
    """Remove a markup rule."""
    s.execute(_MARKUP_TOMB, {"id": rule, "org": org, "at": at})


def markup_tombstone_scoped(s: Session, org: UUID, nodes: Sequence[UUID], at: datetime) -> list[UUID]:
    """Remove the rules scoped to removed nodes; returns their ids."""
    if not nodes:
        return []
    return [r.id for r in s.execute(_MARKUP_TOMB_SCOPED, {"org": org, "ids": list(nodes), "at": at})]
