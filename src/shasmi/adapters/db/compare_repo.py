"""SQL for alternative estimates (estimate_options) and the deep revision compare (track T1).

A snapshot made from migration 0023 on also freezes the live items' rate build-ups and the project
resources (snapshot_worksheet_lines, snapshot_resources) and sets snapshots.detail_kept. Those rows are
history: the app inserts and reads them, never updates or deletes them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row

__all__ = [
    "buildup_lines",
    "detail_copy",
    "item_lines",
    "option_counts",
    "option_demote_selected",
    "option_get",
    "option_insert",
    "option_lock",
    "option_page",
    "option_update",
    "resource_rows",
    "snapshot_manual_insert",
    "snapshot_of",
]

_WS_COPY = text("""
INSERT INTO shasmi.snapshot_worksheet_lines (org_id, snapshot_id, project_id, line_id, item_node_id, sort_key,
       line_type, resource_id, resource_code, var_name, label, formula_expr, coefficient, wastage_pct, per,
       line_amount)
SELECT w.org_id, :snapshot, w.project_id, w.id, w.boq_item_id, w.sort_key, w.line_type, w.resource_id,
       r.resource_code, w.var_name, w.label, w.formula_expr, w.coefficient, w.wastage_pct, w.per,
       w.line_amount
  FROM shasmi.boq_worksheet_lines w
  JOIN shasmi.boq_nodes n ON n.org_id = w.org_id AND n.id = w.boq_item_id AND n.deleted_at IS NULL
  LEFT JOIN shasmi.project_resources r ON r.org_id = w.org_id AND r.id = w.resource_id
 WHERE w.org_id = :org AND w.project_id = :project AND w.deleted_at IS NULL
""")
_RES_COPY = text("""
INSERT INTO shasmi.snapshot_resources (org_id, snapshot_id, project_id, resource_id, resource_code,
       resource_kind, category, description, unit, currency, per, base_rate, net_qty)
SELECT r.org_id, :snapshot, r.project_id, r.id, r.resource_code, r.resource_kind, r.category, r.description,
       r.unit, r.currency, r.per, r.base_rate, r.net_qty
  FROM shasmi.project_resources r
 WHERE r.org_id = :org AND r.project_id = :project AND r.deleted_at IS NULL
""")
_SNAP_MANUAL = text("""
INSERT INTO shasmi.snapshots (id, org_id, project_id, rev, kind, label, tender_rev_no, storage_key,
       payload_sha256, net_total, gross_total, created_by, created_at)
VALUES (:id, :org, :project, :rev, 'MANUAL', :label, NULL, NULL, '\\x', :net, :gross, :by, :at)
""")
_KEPT = text("UPDATE shasmi.snapshots SET detail_kept = true WHERE org_id = :org AND id = :snapshot")
_SNAP_OF = text("""
SELECT s.id, s.detail_kept, coalesce(s.gross_total, 0) AS gross_total, s.net_total
  FROM shasmi.snapshots s WHERE s.org_id = :org AND s.project_id = :project AND s.id = :id
""")
_ITEMS = text("""
SELECT node_id, ref_code, description, unit, status, pricing_mode, parent_id, qty, gross_unit_rate,
       gross_total, net_unit_rate, net_total, seq
  FROM shasmi.snapshot_lines WHERE org_id = :org AND snapshot_id = :snapshot AND node_type = 'ITEM'
 ORDER BY seq
""")
_BUILDUPS = text("""
SELECT w.line_id, w.item_node_id, w.sort_key, w.line_type, w.resource_id, w.resource_code, w.var_name,
       w.label, w.formula_expr, w.coefficient, w.wastage_pct, w.per, w.line_amount, l.ref_code, l.qty, l.seq
  FROM shasmi.snapshot_worksheet_lines w
  LEFT JOIN shasmi.snapshot_lines l
    ON l.org_id = w.org_id AND l.snapshot_id = w.snapshot_id AND l.node_id = w.item_node_id
 WHERE w.org_id = :org AND w.snapshot_id = :snapshot
 ORDER BY l.seq, w.sort_key COLLATE "C", w.line_id
""")
_RESOURCES = text("""
SELECT resource_id, resource_code, resource_kind, category, description, unit, currency, per, base_rate,
       net_qty
  FROM shasmi.snapshot_resources WHERE org_id = :org AND snapshot_id = :snapshot
 ORDER BY resource_code COLLATE "C", resource_id
""")
_OPT_ONE = text("""
SELECT o.id, o.option_no, o.name, o.status, o.snapshot_id, o.note, o.created_at, o.version,
       s.gross_total, s.net_total
  FROM shasmi.estimate_options o
  LEFT JOIN shasmi.snapshots s ON s.org_id = o.org_id AND s.id = o.snapshot_id
 WHERE o.org_id = :org AND o.project_id = :project AND o.id = :id AND o.deleted_at IS NULL
""")
_OPT_LOCK = text("""
SELECT id, status, version FROM shasmi.estimate_options
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL FOR UPDATE
""")
_OPT_PAGE = text("""
SELECT o.id, o.option_no, o.name, o.status, o.snapshot_id, o.note, o.created_at, o.version,
       s.gross_total, s.net_total
  FROM shasmi.estimate_options o
  LEFT JOIN shasmi.snapshots s ON s.org_id = o.org_id AND s.id = o.snapshot_id
 WHERE o.org_id = :org AND o.project_id = :project AND o.deleted_at IS NULL
 ORDER BY o.option_no LIMIT :limit OFFSET :offset
""")
_OPT_COUNTS = text("""
SELECT count(*) FILTER (WHERE deleted_at IS NULL AND status <> 'DISCARDED') AS open,
       coalesce(max(option_no), 0) + 1 AS next_no
  FROM shasmi.estimate_options WHERE org_id = :org AND project_id = :project
""")
_OPT_INSERT = text("""
INSERT INTO shasmi.estimate_options (id, org_id, project_id, option_no, name, note, status, snapshot_id,
       created_by, created_at)
VALUES (:id, :org, :project, :no, :name, :note, 'DRAFT', :snapshot, :by, :at)
""")
_OPT_UPDATE = text("""
UPDATE shasmi.estimate_options SET name = :name, note = :note, status = :status, version = version + 1
 WHERE org_id = :org AND id = :id
""")
_OPT_DEMOTE = text("""
UPDATE shasmi.estimate_options SET status = 'DRAFT', version = version + 1
 WHERE org_id = :org AND project_id = :project AND status = 'SELECTED' AND id <> :keep AND deleted_at IS NULL
""")


def detail_copy(s: Session, org: UUID, project: UUID, snapshot: UUID) -> None:
    """Freeze the live build-up lines and project resources into the snapshot and mark it detail_kept."""
    params = {"org": org, "project": project, "snapshot": snapshot}
    s.execute(_WS_COPY, params)
    s.execute(_RES_COPY, params)
    s.execute(_KEPT, params)


def snapshot_manual_insert(s: Session, row: Mapping[str, Any]) -> None:
    """A MANUAL (untendered) snapshot for an option (id, org, project, rev, label, net, gross, by, at)."""
    s.execute(_SNAP_MANUAL, row)


def snapshot_of(s: Session, org: UUID, project: UUID, snapshot: UUID) -> dict[str, Any] | None:
    """One snapshot of the project: id, detail_kept and its frozen totals, or None."""
    return first_row(s, _SNAP_OF, {"org": org, "project": project, "id": snapshot})


def item_lines(s: Session, org: UUID, snapshot: UUID) -> list[dict[str, Any]]:
    """Every frozen item of a snapshot, in tree order."""
    return all_rows(s, _ITEMS, {"org": org, "snapshot": snapshot})


def buildup_lines(s: Session, org: UUID, snapshot: UUID) -> list[dict[str, Any]]:
    """Every frozen build-up line of a snapshot with its item's ref and qty, in item then line order."""
    return all_rows(s, _BUILDUPS, {"org": org, "snapshot": snapshot})


def resource_rows(s: Session, org: UUID, snapshot: UUID) -> list[dict[str, Any]]:
    """Every frozen project resource of a snapshot, by code."""
    return all_rows(s, _RESOURCES, {"org": org, "snapshot": snapshot})


def option_get(s: Session, org: UUID, project: UUID, option: UUID) -> dict[str, Any] | None:
    """One live option of the project with its snapshot's totals, or None."""
    return first_row(s, _OPT_ONE, {"org": org, "project": project, "id": option})


def option_lock(s: Session, org: UUID, project: UUID, option: UUID) -> dict[str, Any] | None:
    """Lock one live option of the project for an update (id, status, version), or None."""
    return first_row(s, _OPT_LOCK, {"org": org, "project": project, "id": option})


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def option_page(s: Session, org: UUID, project: UUID, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """The project's live options by number, one page."""
    return all_rows(s, _OPT_PAGE, {"org": org, "project": project, "limit": limit, "offset": offset})


def option_counts(s: Session, org: UUID, project: UUID) -> tuple[int, int]:
    """(open options, the next option number) for the project; call with the project row locked."""
    row = s.execute(_OPT_COUNTS, {"org": org, "project": project}).one()
    return int(row.open), int(row.next_no)


def option_insert(s: Session, row: Mapping[str, Any]) -> None:
    """A DRAFT option (row: id, org, project, no, name, note, snapshot, by, at)."""
    s.execute(_OPT_INSERT, row)


def option_update(s: Session, row: Mapping[str, Any]) -> None:
    """Set an option's name, note and status and bump its version (row: org, id, name, note, status)."""
    s.execute(_OPT_UPDATE, row)


def option_demote_selected(s: Session, org: UUID, project: UUID, keep: UUID) -> None:
    """Put any other SELECTED option of the project back to DRAFT (one tendered option at a time)."""
    s.execute(_OPT_DEMOTE, {"org": org, "project": project, "keep": keep})
