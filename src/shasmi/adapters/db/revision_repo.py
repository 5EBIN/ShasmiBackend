"""SQL for tender revisions (snapshots, snapshot_lines, boq_revisions) and job reads (jobs).

A snapshot copies the live BOQ in tree order inside the database (no row passes through Python), and its
payload_sha256 is the SHA-256 of the lines as JSON arrays, one per line in seq order. History rows are
never updated or deleted by the app (migrations 0001, 0016).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row

__all__ = [
    "current_rev",
    "diff_page",
    "job_get",
    "job_open",
    "revision_get",
    "revision_insert",
    "revision_page",
    "snapshot_copy",
    "snapshot_insert",
    "snapshot_seal",
    "tender_rev_next",
]

_REV = text(
    "SELECT coalesce(max(rev), 0) FROM shasmi.change_events WHERE project_id = :project AND org_id = :org"
)
_TENDER_NEXT = text("""
SELECT coalesce(max(tender_rev_no), 0) + 1 FROM shasmi.snapshots
 WHERE org_id = :org AND project_id = :project AND kind = 'TENDER_REV'
""")
_SNAP = text("""
INSERT INTO shasmi.snapshots (id, org_id, project_id, rev, kind, label, tender_rev_no, storage_key,
       payload_sha256, net_total, gross_total, created_by, created_at)
VALUES (:id, :org, :project, :rev, 'TENDER_REV', :label, :tender_rev_no, NULL, '\\x', :net, :gross, :by, :at)
""")
_COPY = text("""
WITH RECURSIVE t AS (
  SELECT r.id, ARRAY[r.sort_key COLLATE "C"] AS ord FROM shasmi.boq_nodes r
   WHERE r.org_id = :org AND r.project_id = :project AND r.parent_id IS NULL AND r.deleted_at IS NULL
  UNION ALL
  SELECT c.id, t.ord || (c.sort_key COLLATE "C") FROM shasmi.boq_nodes c JOIN t ON c.parent_id = t.id
   WHERE c.org_id = :org AND c.project_id = :project AND c.deleted_at IS NULL
)
INSERT INTO shasmi.snapshot_lines (org_id, snapshot_id, project_id, seq, node_id, parent_id, node_type,
       ref_code, description, unit, qty, status, pricing_mode, net_unit_rate, gross_unit_rate, net_total,
       gross_total)
SELECT n.org_id, :snapshot, n.project_id, row_number() OVER (ORDER BY t.ord), n.id, n.parent_id,
       n.node_type,
       n.ref_code, n.description, n.unit, n.qty, n.status, n.pricing_mode, n.net_unit_rate, n.gross_unit_rate,
       n.net_total, n.gross_total
  FROM shasmi.boq_nodes n JOIN t ON t.id = n.id
 WHERE n.org_id = :org AND n.project_id = :project
""")
_SEAL = text("""
UPDATE shasmi.snapshots s SET payload_sha256 = coalesce((
  SELECT sha256(convert_to(string_agg(
           jsonb_build_array(l.seq, l.node_id, l.parent_id, l.node_type, l.ref_code, l.description, l.unit,
             l.qty::text, l.status, l.pricing_mode, l.net_unit_rate::text, l.gross_unit_rate::text,
             l.net_total::text, l.gross_total::text)::text,
           E'\\n' ORDER BY l.seq), 'UTF8'))
    FROM shasmi.snapshot_lines l WHERE l.org_id = :org AND l.snapshot_id = :snapshot), sha256(''::bytea))
 WHERE s.org_id = :org AND s.id = :snapshot
""")
_REVISION = text("""
INSERT INTO shasmi.boq_revisions (id, org_id, project_id, base_snapshot_id, label, status, note, created_by,
       created_at)
VALUES (:id, :org, :project, :snapshot, :label, 'APPLIED', :note, :by, :at)
""")
_REV_ONE = text("""
SELECT r.id, r.label, r.status, r.base_snapshot_id AS snapshot_id, r.created_at, r.note,
       coalesce(s.gross_total, 0) AS gross_total, s.net_total
  FROM shasmi.boq_revisions r JOIN shasmi.snapshots s ON s.org_id = r.org_id AND s.id = r.base_snapshot_id
 WHERE r.org_id = :org AND r.project_id = :project AND r.id = :id
""")
_REV_PAGE = text("""
SELECT r.id, r.label, r.status, r.base_snapshot_id AS snapshot_id, r.created_at, r.note,
       coalesce(s.gross_total, 0) AS gross_total, s.net_total
  FROM shasmi.boq_revisions r JOIN shasmi.snapshots s ON s.org_id = r.org_id AND s.id = r.base_snapshot_id
 WHERE r.org_id = :org AND r.project_id = :project
 ORDER BY r.created_at DESC, r.id DESC LIMIT :limit OFFSET :offset
""")
# Items only, `new` against `old`: lines in the new snapshot's order, then removed lines in the old one's.
_DIFF = text("""
SELECT coalesce(n.node_id, o.node_id) AS node_id, coalesce(n.ref_code, o.ref_code) AS ref,
       o.node_id IS NOT NULL AS had_old, n.node_id IS NOT NULL AS has_new,
       o.ref_code AS old_ref, n.ref_code AS new_ref, o.description AS old_description,
       n.description AS new_description, o.unit AS old_unit, n.unit AS new_unit, o.status AS old_status,
       n.status AS new_status, o.pricing_mode AS old_pricing_mode, n.pricing_mode AS new_pricing_mode,
       o.parent_id AS old_parent, n.parent_id AS new_parent, o.qty AS old_qty, n.qty AS new_qty,
       o.gross_unit_rate AS old_gross_unit_rate, n.gross_unit_rate AS new_gross_unit_rate,
       o.gross_total AS old_gross_total, n.gross_total AS new_gross_total
  FROM (SELECT * FROM shasmi.snapshot_lines WHERE org_id = :org AND snapshot_id = :new
         AND node_type = 'ITEM') n
  FULL JOIN (SELECT * FROM shasmi.snapshot_lines WHERE org_id = :org AND snapshot_id = :old
              AND node_type = 'ITEM') o ON o.node_id = n.node_id
 WHERE n.node_id IS NULL OR o.node_id IS NULL
    OR (n.ref_code, n.description, n.unit, n.status, n.pricing_mode, n.parent_id, n.qty, n.gross_unit_rate,
        n.gross_total)
       IS DISTINCT FROM
       (o.ref_code, o.description, o.unit, o.status, o.pricing_mode, o.parent_id, o.qty, o.gross_unit_rate,
        o.gross_total)
 ORDER BY n.seq IS NULL, n.seq, o.seq
 LIMIT :limit OFFSET :offset
""")
_JOB_ONE = text("""
SELECT id, kind, status, created_at, finished_at, last_error AS error, result_key, requested_by
  FROM shasmi.jobs
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND id = :id
""")
_JOB_OPEN = text("""
SELECT id, kind, status, created_at, finished_at, last_error AS error, result_key, requested_by
  FROM shasmi.jobs
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
   AND kind = :kind AND status = 'QUEUED' AND attempts = 0 ORDER BY created_at LIMIT 1
""")


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def current_rev(s: Session, org: UUID, project: UUID) -> int:
    """The project's latest change log rev (0 before any change)."""
    return int(s.execute(_REV, {"org": org, "project": project}).scalar_one())


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def tender_rev_next(s: Session, org: UUID, project: UUID) -> int:
    """The next tender revision number (call with the project row locked)."""
    return int(s.execute(_TENDER_NEXT, {"org": org, "project": project}).scalar_one())


def snapshot_insert(s: Session, row: Mapping[str, Any]) -> None:
    """A TENDER_REV snapshot row (row: id, org, project, rev, label, tender_rev_no, net, gross, by, at)."""
    s.execute(_SNAP, row)


def snapshot_copy(s: Session, org: UUID, project: UUID, snapshot: UUID) -> None:
    """Copy the live BOQ into the snapshot's lines in tree order."""
    s.execute(_COPY, {"org": org, "project": project, "snapshot": snapshot})


def snapshot_seal(s: Session, org: UUID, snapshot: UUID) -> None:
    """Set payload_sha256 from the snapshot's lines."""
    s.execute(_SEAL, {"org": org, "snapshot": snapshot})


def revision_insert(s: Session, row: Mapping[str, Any]) -> None:
    """A revision over a snapshot (row: id, org, project, snapshot, label, note, by, at)."""
    s.execute(_REVISION, row)


def revision_get(s: Session, org: UUID, project: UUID, revision: UUID) -> dict[str, Any] | None:
    """One revision of the project with its frozen totals, or None."""
    return first_row(s, _REV_ONE, {"org": org, "project": project, "id": revision})


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def revision_page(s: Session, org: UUID, project: UUID, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """The project's revisions, newest first, one page."""
    return all_rows(s, _REV_PAGE, {"org": org, "project": project, "limit": limit, "offset": offset})


def diff_page(
    s: Session, org: UUID, snapshots: tuple[UUID, UUID], *, limit: int, offset: int
) -> list[dict[str, Any]]:
    """Items that differ between two snapshots (newer, older), both sides' values, one page."""
    new, old = snapshots
    return all_rows(s, _DIFF, {"org": org, "new": new, "old": old, "limit": limit, "offset": offset})


def job_get(s: Session, org: UUID, project: UUID, job: UUID) -> dict[str, Any] | None:
    """One job of the project, or None."""
    return first_row(s, _JOB_ONE, {"org": org, "project": project, "id": job})


def job_open(s: Session, org: UUID, project: UUID, kind: str) -> dict[str, Any] | None:
    """The oldest job of this kind still waiting for its first run, or None."""
    return first_row(s, _JOB_OPEN, {"org": org, "project": project, "kind": kind})
