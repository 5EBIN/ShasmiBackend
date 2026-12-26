"""SQL for quantity takeoff: drawing files and sheets, viewports, measurements, tool sets, model files.

Measurements live in takeoff_markups (coords holds {"points": [...], "cutouts": [[...]]}); a sheet is
superseded when a live sheet names it in supersedes_id, and only measurements on sheets nobody supersedes
count in the legend and in quantities.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row

__all__ = [
    "attachment_get",
    "attachment_insert",
    "item_units",
    "markup_get",
    "markup_insert",
    "markup_list",
    "markup_lock",
    "markup_set",
    "markups_counted",
    "markups_of_sheet",
    "model_insert",
    "model_list",
    "sheet_get",
    "sheet_insert",
    "sheet_list",
    "sheet_lock",
    "sheet_set",
    "toolsets_get",
    "toolsets_replace",
    "viewports_of",
    "viewports_replace",
]

_ATTACH = text("""
INSERT INTO shasmi.attachments (id, org_id, project_id, file_name, mime, sha256, storage_key, uploaded_by,
       uploaded_at)
VALUES (:id, :org, :project, :file_name, :mime, decode(:sha, 'hex'), :key, :by, :at)
""")
_ATTACH_GET = text("""
SELECT id, file_name, storage_key FROM shasmi.attachments
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL
""")
_SHEET_INSERT = text("""
INSERT INTO shasmi.drawing_sheets (id, org_id, project_id, sheet_no, rev_no, file_id, page_no, supersedes_id,
       page_width, page_height, created_at)
VALUES (:id, :org, :project, :sheet_no, :rev_no, :file, :page, :supersedes, :w, :h, :at)
""")
_SHEET_GET = text("""
SELECT s.id, s.project_id, s.sheet_no, s.rev_no, s.page_no, s.supersedes_id, s.version, s.page_width,
s.page_height, s.created_at, a.file_name, a.storage_key,
(SELECT n.id FROM shasmi.drawing_sheets n WHERE n.org_id = s.org_id AND n.supersedes_id = s.id
   AND n.deleted_at IS NULL LIMIT 1) AS superseded_by_id,
(SELECT count(*) FROM shasmi.takeoff_markups m WHERE m.org_id = s.org_id AND m.sheet_id = s.id
   AND m.deleted_at IS NULL) AS measurement_count,
(SELECT count(*) FROM shasmi.takeoff_markups m WHERE m.org_id = s.org_id AND m.sheet_id = s.id
   AND m.deleted_at IS NULL AND m.review_state = 'UNREVIEWED') AS unreviewed_count
  FROM shasmi.drawing_sheets s JOIN shasmi.attachments a ON a.org_id = s.org_id AND a.id = s.file_id
WHERE s.org_id = :org AND s.project_id = :project AND s.deleted_at IS NULL AND s.id = :id
""")
_SHEET_LOCK = text("""
SELECT id, version FROM shasmi.drawing_sheets
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL FOR UPDATE
""")
_SHEET_LIST = text("""
SELECT s.id, s.project_id, s.sheet_no, s.rev_no, s.page_no, s.supersedes_id, s.version, s.page_width,
s.page_height, s.created_at, a.file_name, a.storage_key,
(SELECT n.id FROM shasmi.drawing_sheets n WHERE n.org_id = s.org_id AND n.supersedes_id = s.id
   AND n.deleted_at IS NULL LIMIT 1) AS superseded_by_id,
(SELECT count(*) FROM shasmi.takeoff_markups m WHERE m.org_id = s.org_id AND m.sheet_id = s.id
   AND m.deleted_at IS NULL) AS measurement_count,
(SELECT count(*) FROM shasmi.takeoff_markups m WHERE m.org_id = s.org_id AND m.sheet_id = s.id
   AND m.deleted_at IS NULL AND m.review_state = 'UNREVIEWED') AS unreviewed_count
  FROM shasmi.drawing_sheets s JOIN shasmi.attachments a ON a.org_id = s.org_id AND a.id = s.file_id
WHERE s.org_id = :org AND s.project_id = :project AND s.deleted_at IS NULL
 ORDER BY (SELECT count(*) FROM shasmi.drawing_sheets n WHERE n.org_id = s.org_id AND n.supersedes_id = s.id
             AND n.deleted_at IS NULL) > 0, s.sheet_no, s.created_at DESC, s.id
 LIMIT :limit OFFSET :offset
""")
_SHEET_SET = text("""
UPDATE shasmi.drawing_sheets SET sheet_no = :sheet_no, rev_no = :rev_no, version = version + 1
 WHERE org_id = :org AND id = :id
""")
_VIEWPORTS = text("""
SELECT id, name, bbox, scale, unit FROM shasmi.sheet_viewports
 WHERE org_id = :org AND sheet_id = :sheet AND deleted_at IS NULL ORDER BY name, id
""")
_VP_INSERT = text("""
INSERT INTO shasmi.sheet_viewports (id, org_id, project_id, sheet_id, name, bbox, scale, unit)
VALUES (:id, :org, :project, :sheet, :name, CAST(:bbox AS jsonb), :scale, :unit)
""")
_VP_UPDATE = text("""
UPDATE shasmi.sheet_viewports SET name = :name, bbox = CAST(:bbox AS jsonb), scale = :scale, unit = :unit,
       version = version + 1
 WHERE org_id = :org AND sheet_id = :sheet AND id = :id AND deleted_at IS NULL
""")
_VP_DROP = text("""
UPDATE shasmi.sheet_viewports SET deleted_at = :at
 WHERE org_id = :org AND sheet_id = :sheet AND deleted_at IS NULL AND NOT (id = ANY(:keep))
""").bindparams(bindparam("keep", type_=ARRAY(PG_UUID(as_uuid=True))))
_M_INSERT = text("""
INSERT INTO shasmi.takeoff_markups (id, org_id, project_id, sheet_id, boq_item_id, geometry, coords, deduct,
       qty, unit, viewport_id, label, depth, height, review_state)
VALUES (:id, :org, :project, :sheet, :item, :geometry, CAST(:coords AS jsonb), :deduct, :qty, :unit,
        :viewport, :label, :depth, :height, :review_state)
""")
_M_GET = text("""
SELECT id, sheet_id, boq_item_id, geometry, coords, deduct, qty, unit, viewport_id, label, depth, height,
review_state, version FROM shasmi.takeoff_markups
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL
""")
_M_LOCK = text("""
SELECT id, sheet_id, boq_item_id, geometry, coords, deduct, qty, unit, viewport_id, label, depth, height,
review_state, version FROM shasmi.takeoff_markups
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL FOR UPDATE
""")
_M_SET = text("""
UPDATE shasmi.takeoff_markups SET boq_item_id = :item, coords = CAST(:coords AS jsonb), qty = :qty,
       unit = :unit, viewport_id = :viewport, label = :label, depth = :depth, height = :height,
       review_state = :review_state, deleted_at = :deleted_at, version = version + 1
 WHERE org_id = :org AND id = :id
""")
_M_LIST = text("""
SELECT id, sheet_id, boq_item_id, geometry, coords, deduct, qty, unit, viewport_id, label, depth, height,
review_state, version FROM shasmi.takeoff_markups
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
   AND (CAST(:sheet AS uuid) IS NULL OR sheet_id = CAST(:sheet AS uuid))
   AND (CAST(:state AS text) IS NULL OR review_state = CAST(:state AS text))
 ORDER BY sheet_id, id LIMIT :limit OFFSET :offset
""")
_M_OF_SHEET = text("""
SELECT id, sheet_id, boq_item_id, geometry, coords, deduct, qty, unit, viewport_id, label, depth, height,
review_state, version FROM shasmi.takeoff_markups
 WHERE org_id = :org AND sheet_id = :sheet AND deleted_at IS NULL ORDER BY id
""")
_M_COUNTED = text("""
SELECT m.id, m.sheet_id, m.boq_item_id, m.geometry, m.coords, m.deduct, m.qty, m.unit, m.viewport_id, m.label,
m.depth, m.height, m.review_state, m.version FROM shasmi.takeoff_markups m
  JOIN shasmi.drawing_sheets s ON s.org_id = m.org_id AND s.id = m.sheet_id AND s.deleted_at IS NULL
 WHERE m.org_id = :org AND m.project_id = :project AND m.deleted_at IS NULL
   AND NOT EXISTS (SELECT 1 FROM shasmi.drawing_sheets n WHERE n.org_id = s.org_id AND n.supersedes_id = s.id
                     AND n.deleted_at IS NULL)
 ORDER BY m.boq_item_id NULLS LAST, m.label NULLS LAST, m.id
""")
_ITEM_UNITS = text("""
SELECT id, unit, node_type, qty_source, ref_code, description, deleted_at FROM shasmi.boq_nodes
 WHERE org_id = :org AND project_id = :project AND id = ANY(:ids)
""").bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_TOOLS = text("""
SELECT id, name, tools, version FROM shasmi.takeoff_tool_sets
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL ORDER BY name
""")
_TOOLS_VERSION = text("""
SELECT coalesce(max(version), 1) AS v FROM shasmi.takeoff_tool_sets
 WHERE org_id = :org AND project_id = :project
""")
_TOOLS_DROP = text("""
UPDATE shasmi.takeoff_tool_sets SET deleted_at = :at
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_TOOLS_INSERT = text("""
INSERT INTO shasmi.takeoff_tool_sets (id, org_id, project_id, name, tools, created_by, created_at, version)
VALUES (:id, :org, :project, :name, CAST(:tools AS jsonb), :by, :at, :version)
""")
_MODEL_INSERT = text("""
INSERT INTO shasmi.model_files (id, org_id, project_id, kind, file_name, storage_key, sha256, size_bytes,
       uploaded_by, created_at)
VALUES (:id, :org, :project, :kind, :file_name, :key, :sha, :size, :by, :at)
""")
_MODEL_LIST = text("""
SELECT id, kind, file_name, size_bytes, status, created_at FROM shasmi.model_files
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
 ORDER BY created_at DESC, id LIMIT :limit OFFSET :offset
""")


def attachment_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Record an uploaded file (sha is the hex SHA-256; key is its storage key)."""
    s.execute(_ATTACH, dict(row))


def attachment_get(s: Session, org: UUID, project: UUID, file_id: UUID) -> dict[str, Any] | None:
    """A live attachment of the project (id, file_name, storage_key)."""
    return first_row(s, _ATTACH_GET, {"org": org, "project": project, "id": file_id})


def sheet_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Insert one drawing sheet (a page of an attachment), optionally superseding another."""
    s.execute(_SHEET_INSERT, dict(row))


def sheet_get(s: Session, org: UUID, project: UUID, sheet: UUID) -> dict[str, Any] | None:
    """A live sheet with its file, successor and measurement counts."""
    return first_row(s, _SHEET_GET, {"org": org, "project": project, "id": sheet})


def sheet_lock(s: Session, org: UUID, project: UUID, sheet: UUID) -> dict[str, Any] | None:
    """Lock a live sheet row (id, version)."""
    return first_row(s, _SHEET_LOCK, {"org": org, "project": project, "id": sheet})


# registry-allow-duplicate: one repository function per query; the SQL differs
def sheet_list(s: Session, org: UUID, project: UUID, offset: int, limit: int) -> list[dict[str, Any]]:
    """The project's sheets, current revisions first."""
    return all_rows(s, _SHEET_LIST, {"org": org, "project": project, "offset": offset, "limit": limit})


def sheet_set(s: Session, org: UUID, sheet: UUID, numbers: tuple[str, str | None]) -> None:
    """Renumber a sheet (sheet_no, rev_no) and bump its version."""
    sheet_no, rev_no = numbers
    s.execute(_SHEET_SET, {"org": org, "id": sheet, "sheet_no": sheet_no, "rev_no": rev_no})


def viewports_of(s: Session, org: UUID, sheet: UUID) -> list[dict[str, Any]]:
    """A sheet's live viewports."""
    return all_rows(s, _VIEWPORTS, {"org": org, "sheet": sheet})


def viewports_replace(
    s: Session, at: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], existing: set[UUID]
) -> None:
    """Make a sheet's viewports exactly `rows` (id, name, bbox, scale, unit): update kept ids, insert new
    ones, tombstone the rest. `at` holds org, project, sheet and now."""
    org, sheet = at["org"], at["sheet"]
    s.execute(_VP_DROP, {"org": org, "sheet": sheet, "keep": [r["id"] for r in rows], "at": at["now"]})
    for r in rows:
        params = {"org": org, "project": at["project"], "sheet": sheet, **r, "bbox": json.dumps(r["bbox"])}
        s.execute(_VP_UPDATE if r["id"] in existing else _VP_INSERT, params)


def markup_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Insert a measurement (coords as a dict of points and cutouts)."""
    s.execute(_M_INSERT, dict(row) | {"coords": json.dumps(row["coords"])})


def markup_get(s: Session, org: UUID, project: UUID, mid: UUID) -> dict[str, Any] | None:
    """A live measurement of the project."""
    return first_row(s, _M_GET, {"org": org, "project": project, "id": mid})


def markup_lock(s: Session, org: UUID, project: UUID, mid: UUID) -> dict[str, Any] | None:
    """markup_get() FOR UPDATE."""
    return first_row(s, _M_LOCK, {"org": org, "project": project, "id": mid})


def markup_set(s: Session, org: UUID, row: Mapping[str, Any]) -> None:
    """Write a measurement's editable columns (and deleted_at for a removal); bumps its version."""
    params = {
        k: row.get(k)
        for k in ("item", "qty", "unit", "viewport", "label", "depth", "height", "review_state", "deleted_at")
    }
    s.execute(_M_SET, params | {"org": org, "id": row["id"], "coords": json.dumps(row["coords"])})


def markup_list(s: Session, where: Mapping[str, Any], offset: int, limit: int) -> list[dict[str, Any]]:
    """A page of live measurements; `where` holds org, project, sheet and state (None for any)."""
    return all_rows(
        s,
        _M_LIST,
        {k: where.get(k) for k in ("org", "project", "sheet", "state")} | {"offset": offset, "limit": limit},
    )


def markups_of_sheet(s: Session, org: UUID, sheet: UUID) -> list[dict[str, Any]]:
    """Every live measurement on one sheet."""
    return all_rows(s, _M_OF_SHEET, {"org": org, "sheet": sheet})


def markups_counted(s: Session, org: UUID, project: UUID) -> list[dict[str, Any]]:
    """Live measurements on current (not superseded) sheets: what the legend and quantities count."""
    return all_rows(s, _M_COUNTED, {"org": org, "project": project})


def item_units(s: Session, org: UUID, project: UUID, ids: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    """id -> {unit, node_type, qty_source, ref_code, description, deleted_at} for BOQ nodes of the project
    (removed ones too, so exports still name them)."""
    return {r["id"]: r for r in all_rows(s, _ITEM_UNITS, {"org": org, "project": project, "ids": list(ids)})}


def toolsets_get(s: Session, org: UUID, project: UUID) -> tuple[list[dict[str, Any]], int]:
    """The project's live tool sets and their version (1 before the first save)."""
    rows = all_rows(s, _TOOLS, {"org": org, "project": project})
    return rows, int(first_row(s, _TOOLS_VERSION, {"org": org, "project": project})["v"])  # type: ignore[index]


def toolsets_replace(
    s: Session, at: Mapping[str, Any], sets: Mapping[str, Sequence[Any]], ids: Sequence[UUID]
) -> None:
    """Tombstone the live tool sets and insert `sets` (ids: one new id per set, in order). `at` holds org,
    project, by, now and the new version."""
    org, project = at["org"], at["project"]
    s.execute(_TOOLS_DROP, {"org": org, "project": project, "at": at["now"]})
    for sid, (name, tools) in zip(ids, sets.items(), strict=True):
        s.execute(
            _TOOLS_INSERT,
            {
                "id": sid,
                "org": org,
                "project": project,
                "name": name,
                "tools": json.dumps(list(tools)),
                "by": at["by"],
                "at": at["now"],
                "version": at["version"],
            },
        )


def model_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Record a stored DWG or IFC file."""
    s.execute(_MODEL_INSERT, dict(row))


# registry-allow-duplicate: one repository function per query; the SQL differs
def model_list(s: Session, org: UUID, project: UUID, offset: int, limit: int) -> list[dict[str, Any]]:
    """A page of the project's model files, newest first."""
    return all_rows(s, _MODEL_LIST, {"org": org, "project": project, "offset": offset, "limit": limit})
