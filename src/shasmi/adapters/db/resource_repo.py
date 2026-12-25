"""SQL for project resources (simple and complex), recipe lines (complex_resource_lines) and item
worksheet lines (boq_worksheet_lines). The MASTER project's resources are the company library."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.adapters.db._unique import insert_unique

__all__ = [
    "line_get",
    "line_insert",
    "line_keys",
    "line_tombstone",
    "line_update",
    "lines_of",
    "recipe_get",
    "recipe_insert",
    "recipe_keys",
    "recipe_lines",
    "recipe_tombstone",
    "recipe_update",
    "resource_get",
    "resource_insert",
    "resource_list",
    "resource_tombstone",
    "resource_tombstone_recipe",
    "resource_update",
    "resource_uses",
]

_RES_GET = text("""
SELECT id, resource_code, resource_kind, category, description, unit, base_rate, currency, per,
       rate_source, llc,
       version
  FROM shasmi.project_resources
 WHERE id = :id AND org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_RES_LOCK = text("""
SELECT id, resource_code, resource_kind, category, description, unit, base_rate, currency, per,
       rate_source, llc,
       version
  FROM shasmi.project_resources
 WHERE id = :id AND org_id = :org AND project_id = :project AND deleted_at IS NULL FOR UPDATE
""")
_RES_LIST = text("""
SELECT id, resource_code, resource_kind, category, description, unit, base_rate, currency, per,
       rate_source, llc,
       version
  FROM shasmi.project_resources
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
   AND (:q = '' OR resource_code ILIKE :pattern OR description ILIKE :pattern)
   AND (:category = '' OR category = :category)
 ORDER BY resource_code COLLATE "C", id LIMIT :limit OFFSET :offset
""")
_RES_INSERT = text("""
INSERT INTO shasmi.project_resources (id, org_id, project_id, resource_code, resource_kind, category,
       description,
       unit, base_rate, currency, per)
VALUES (:id, :org, :project, :resource_code, :resource_kind, :category, :description, :unit, :base_rate,
        :currency, :per)
""")
_RES_UPDATE = text("""
UPDATE shasmi.project_resources SET resource_code = :resource_code, category = :category,
       description = :description, unit = :unit, base_rate = :base_rate, currency = :currency, per = :per,
       version = version + 1
 WHERE id = :id AND org_id = :org
""")
_RES_TOMB = text("""
UPDATE shasmi.project_resources SET deleted_at = :at, version = version + 1 WHERE id = :id AND org_id = :org
""")
_RES_USES = text("""
SELECT (SELECT count(*) FROM shasmi.boq_worksheet_lines w
         WHERE w.org_id = :org AND w.resource_id = :id AND w.deleted_at IS NULL)
     + (SELECT count(*) FROM shasmi.complex_resource_lines l
         WHERE l.org_id = :org AND l.child_resource_id = :id AND l.deleted_at IS NULL)
""")
_RECIPE = text("""
SELECT l.id, l.child_resource_id, c.resource_code AS child_code, l.formula_expr, l.coefficient, l.wastage_pct,
       l.sort_key, l.version
  FROM shasmi.complex_resource_lines l
  JOIN shasmi.project_resources c ON c.id = l.child_resource_id AND c.org_id = l.org_id
 WHERE l.org_id = :org AND l.parent_resource_id = :parent AND l.deleted_at IS NULL
 ORDER BY l.sort_key COLLATE "C"
""")
_RECIPE_LOCK = text("""
SELECT id, parent_resource_id, child_resource_id, formula_expr, wastage_pct, sort_key, version
  FROM shasmi.complex_resource_lines
 WHERE id = :id AND org_id = :org AND parent_resource_id = :parent AND deleted_at IS NULL FOR UPDATE
""")
_RECIPE_KEYS = text("""
SELECT id, sort_key, deleted_at IS NULL AS live FROM shasmi.complex_resource_lines
 WHERE org_id = :org AND parent_resource_id = :parent ORDER BY sort_key COLLATE "C"
""")
_RECIPE_INSERT = text("""
INSERT INTO shasmi.complex_resource_lines (id, org_id, project_id, parent_resource_id, child_resource_id,
       formula_expr, coefficient, wastage_pct, sort_key)
VALUES (:id, :org, :project, :parent, :child, :formula_expr, 0, :wastage_pct, :sort_key)
""")
_RECIPE_UPDATE = text("""
UPDATE shasmi.complex_resource_lines SET child_resource_id = :child_resource_id, formula_expr = :formula_expr,
       wastage_pct = :wastage_pct, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_RECIPE_TOMB = text("""
UPDATE shasmi.complex_resource_lines SET deleted_at = :at, version = version + 1
 WHERE org_id = :org AND (id = :id OR parent_resource_id = :parent) AND deleted_at IS NULL
""")
_LINES = text("""
SELECT w.id, w.sort_key, w.line_type, w.resource_id, r.resource_code, w.var_name, w.label, w.formula_expr,
       w.wastage_pct, w.per, w.coefficient, w.line_amount, w.version
  FROM shasmi.boq_worksheet_lines w
  LEFT JOIN shasmi.project_resources r ON r.id = w.resource_id AND r.org_id = w.org_id
 WHERE w.org_id = :org AND w.boq_item_id = :item AND w.deleted_at IS NULL
 ORDER BY w.sort_key COLLATE "C"
""")
_LINE_LOCK = text("""
SELECT id, boq_item_id, sort_key, line_type, resource_id, var_name, label, formula_expr, wastage_pct,
       per, version
  FROM shasmi.boq_worksheet_lines
 WHERE id = :id AND org_id = :org AND boq_item_id = :item AND deleted_at IS NULL FOR UPDATE
""")
_LINE_KEYS = text("""
SELECT id, sort_key, deleted_at IS NULL AS live FROM shasmi.boq_worksheet_lines
 WHERE org_id = :org AND boq_item_id = :item ORDER BY sort_key COLLATE "C"
""")
_LINE_INSERT = text("""
INSERT INTO shasmi.boq_worksheet_lines (id, org_id, project_id, boq_item_id, sort_key, line_type, resource_id,
       var_name, label, formula_expr, wastage_pct, per)
VALUES (:id, :org, :project, :item, :sort_key, :line_type, :resource_id, :var_name, :label, :formula_expr,
        :wastage_pct, :per)
""")
_LINE_UPDATE = text("""
UPDATE shasmi.boq_worksheet_lines SET resource_id = :resource_id, var_name = :var_name, label = :label,
       formula_expr = :formula_expr, wastage_pct = :wastage_pct, per = :per, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_LINE_TOMB = text("""
UPDATE shasmi.boq_worksheet_lines SET deleted_at = :at, version = version + 1 WHERE id = :id AND org_id = :org
""")


# registry-allow-duplicate: thin read wrapper like approval_get, different table
def resource_get(
    s: Session, org: UUID, project: UUID, rid: UUID, *, lock: bool = False
) -> dict[str, Any] | None:
    """A live resource of the project (locked for update when asked)."""
    return first_row(s, _RES_LOCK if lock else _RES_GET, {"id": rid, "org": org, "project": project})


def resource_list(s: Session, org: UUID, project: UUID, page: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Live resources by code. `page`: q (text search), category, limit, offset."""
    q = str(page.get("q") or "")
    params = {
        "org": org,
        "project": project,
        "q": q,
        "pattern": f"%{q}%",
        "category": page.get("category") or "",
    }
    return all_rows(s, _RES_LIST, params | {"limit": page["limit"], "offset": page["offset"]})


def resource_insert(s: Session, row: Mapping[str, Any]) -> bool:
    """Insert a resource; False when the code is taken (also by a removed resource)."""
    return insert_unique(s, _RES_INSERT, row)


def resource_update(s: Session, org: UUID, rid: UUID, v: Mapping[str, Any]) -> bool:
    """Write a resource's inputs; False when the new code is taken."""
    keys = ("resource_code", "category", "description", "unit", "base_rate", "currency", "per")
    return insert_unique(s, _RES_UPDATE, {k: v[k] for k in keys} | {"id": rid, "org": org})


def resource_uses(s: Session, org: UUID, rid: UUID) -> int:
    """How many live worksheet and recipe lines use the resource."""
    return int(s.execute(_RES_USES, {"org": org, "id": rid}).scalar_one())


def resource_tombstone(s: Session, org: UUID, rid: UUID, at: datetime) -> None:
    """Remove a resource and its own recipe lines."""
    s.execute(_RES_TOMB, {"id": rid, "org": org, "at": at})
    resource_tombstone_recipe(s, org, rid, at)


def resource_tombstone_recipe(s: Session, org: UUID, rid: UUID, at: datetime) -> None:
    """Remove a complex resource's own recipe lines (the resource stays)."""
    s.execute(_RECIPE_TOMB, {"org": org, "id": None, "parent": rid, "at": at})


def recipe_lines(s: Session, org: UUID, parent: UUID) -> list[dict[str, Any]]:
    """A complex resource's live recipe lines in order."""
    return all_rows(s, _RECIPE, {"org": org, "parent": parent})


def recipe_get(s: Session, org: UUID, parent: UUID, line: UUID) -> dict[str, Any] | None:
    """One live recipe line, locked."""
    return first_row(s, _RECIPE_LOCK, {"id": line, "org": org, "parent": parent})


def recipe_keys(s: Session, org: UUID, parent: UUID) -> list[dict[str, Any]]:
    """Sort keys of every recipe line of a resource (live and removed)."""
    return all_rows(s, _RECIPE_KEYS, {"org": org, "parent": parent})


def recipe_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Insert a recipe line (its coefficient cache is written by the reprice)."""
    s.execute(_RECIPE_INSERT, row)


def recipe_update(s: Session, org: UUID, line: UUID, v: Mapping[str, Any]) -> None:
    """Write a recipe line's inputs."""
    keys = ("child_resource_id", "formula_expr", "wastage_pct")
    s.execute(_RECIPE_UPDATE, {k: v[k] for k in keys} | {"id": line, "org": org})


def recipe_tombstone(s: Session, org: UUID, line: UUID, at: datetime) -> None:
    """Remove one recipe line."""
    s.execute(_RECIPE_TOMB, {"org": org, "id": line, "parent": None, "at": at})


def lines_of(s: Session, org: UUID, item: UUID) -> list[dict[str, Any]]:
    """An item's live worksheet lines in order."""
    return all_rows(s, _LINES, {"org": org, "item": item})


def line_get(s: Session, org: UUID, item: UUID, line: UUID) -> dict[str, Any] | None:
    """One live worksheet line of the item, locked."""
    return first_row(s, _LINE_LOCK, {"id": line, "org": org, "item": item})


def line_keys(s: Session, org: UUID, item: UUID) -> list[dict[str, Any]]:
    """Sort keys of every worksheet line of an item (live and removed)."""
    return all_rows(s, _LINE_KEYS, {"org": org, "item": item})


def line_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Insert a worksheet line (its caches are written by the reprice)."""
    s.execute(_LINE_INSERT, row)


def line_update(s: Session, org: UUID, line: UUID, v: Mapping[str, Any]) -> None:
    """Write a worksheet line's inputs."""
    keys = ("resource_id", "var_name", "label", "formula_expr", "wastage_pct", "per")
    s.execute(_LINE_UPDATE, {k: v[k] for k in keys} | {"id": line, "org": org})


def line_tombstone(s: Session, org: UUID, line: UUID, at: datetime) -> None:
    """Remove one worksheet line."""
    s.execute(_LINE_TOMB, {"id": line, "org": org, "at": at})
