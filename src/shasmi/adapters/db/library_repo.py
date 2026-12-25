"""SQL for the company library (the org's MASTER project): whole-project resource and recipe reads for
copying, provenance and rate history, library promotions (approval_requests of type RATE_PROMOTION) and
the rate-analysis list."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row

__all__ = [
    "KIND",
    "master_project",
    "project_recipes",
    "project_resources",
    "promotion_get",
    "promotion_insert",
    "promotion_list",
    "promotions_pending_from",
    "promotions_set_stale",
    "rate_analysis_items",
    "rate_history_insert",
    "resource_set_source",
]

KIND = "RATE_PROMOTION"

_MASTER = text("""
SELECT id, currency FROM shasmi.projects
 WHERE org_id = :org AND kind = 'MASTER' AND deleted_at IS NULL AND archived_at IS NULL
 ORDER BY created_at, id LIMIT 1
""")
_RESOURCES = text("""
SELECT id, resource_code, resource_kind, category, description, unit, base_rate, currency, per, version
  FROM shasmi.project_resources
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
 ORDER BY resource_code COLLATE "C", id
""")
_RECIPES = text("""
SELECT l.id, l.parent_resource_id, l.child_resource_id, c.resource_code AS child_code, l.formula_expr,
       l.wastage_pct, l.sort_key
  FROM shasmi.complex_resource_lines l
  JOIN shasmi.project_resources c ON c.id = l.child_resource_id AND c.org_id = l.org_id
 WHERE l.org_id = :org AND l.project_id = :project AND l.deleted_at IS NULL
 ORDER BY l.parent_resource_id, l.sort_key COLLATE "C"
""")
_SET_SOURCE = text("""
UPDATE shasmi.project_resources SET rate_source = :source, master_resource_id = :master, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_HISTORY = text("""
INSERT INTO shasmi.rate_history (id, org_id, resource_id, rate, valid_from, source, note)
VALUES (:id, :org, :resource, :rate, :valid_from, :source, :note)
""")
_PROMO_INSERT = text("""
INSERT INTO shasmi.approval_requests (id, org_id, project_id, subject_type, subject_id, subject_hash,
       required_permission, state, requested_by, requested_at, received_at, reason, source_project_id,
       subject_code, subject_rate)
VALUES (:id, :org, :project, 'RATE_PROMOTION', :resource, :hash, 'library.rate.approve', 'SUBMITTED', :by,
        :at, :at, :reason, :source, :code, :rate)
""")
_PROMO_GET = text("""
SELECT a.id, a.source_project_id AS project_id, a.subject_id AS resource_id, a.subject_code AS resource_code,
       a.project_id AS master_id, a.subject_hash, a.state, a.requested_by, a.requested_at, a.decided_by,
       a.decided_at, a.reason, a.subject_rate AS proposed_rate, a.version,
       m.id AS library_resource_id, m.base_rate AS library_rate
  FROM shasmi.approval_requests a
  LEFT JOIN shasmi.project_resources m ON m.org_id = a.org_id AND m.project_id = a.project_id
       AND m.resource_code = a.subject_code AND m.deleted_at IS NULL
 WHERE a.org_id = :org AND a.subject_type = 'RATE_PROMOTION' AND a.deleted_at IS NULL
   AND a.id = :id
""")
_PROMO_LOCK = text("""
SELECT a.id, a.source_project_id AS project_id, a.subject_id AS resource_id, a.subject_code AS resource_code,
       a.project_id AS master_id, a.subject_hash, a.state, a.requested_by, a.requested_at, a.decided_by,
       a.decided_at, a.reason, a.subject_rate AS proposed_rate, a.version,
       m.id AS library_resource_id, m.base_rate AS library_rate
  FROM shasmi.approval_requests a
  LEFT JOIN shasmi.project_resources m ON m.org_id = a.org_id AND m.project_id = a.project_id
       AND m.resource_code = a.subject_code AND m.deleted_at IS NULL
 WHERE a.org_id = :org AND a.subject_type = 'RATE_PROMOTION' AND a.deleted_at IS NULL
   AND a.id = :id FOR UPDATE OF a
""")
_PROMO_LIST = text("""
SELECT a.id, a.source_project_id AS project_id, a.subject_id AS resource_id, a.subject_code AS resource_code,
       a.project_id AS master_id, a.subject_hash, a.state, a.requested_by, a.requested_at, a.decided_by,
       a.decided_at, a.reason, a.subject_rate AS proposed_rate, a.version,
       m.id AS library_resource_id, m.base_rate AS library_rate
  FROM shasmi.approval_requests a
  LEFT JOIN shasmi.project_resources m ON m.org_id = a.org_id AND m.project_id = a.project_id
       AND m.resource_code = a.subject_code AND m.deleted_at IS NULL
 WHERE a.org_id = :org AND a.subject_type = 'RATE_PROMOTION' AND a.deleted_at IS NULL
   AND (:state = '' OR a.state = :state)
 ORDER BY a.requested_at DESC, a.id DESC LIMIT :limit OFFSET :offset
""")
_PROMO_PENDING = text("""
SELECT id, subject_id, subject_hash FROM shasmi.approval_requests
 WHERE org_id = :org AND subject_type = 'RATE_PROMOTION' AND state = 'SUBMITTED' AND deleted_at IS NULL
   AND source_project_id = :project FOR UPDATE
""")
_PROMO_STALE = text("""
UPDATE shasmi.approval_requests SET state = 'STALE', version = version + 1
 WHERE org_id = :org AND id = ANY(:ids) AND state = 'SUBMITTED'
""")
_RA_ITEMS = text("""
WITH RECURSIVE t AS (
  SELECT r.id, ARRAY[r.sort_key COLLATE "C"] AS ord FROM shasmi.boq_nodes r
   WHERE r.org_id = :org AND r.project_id = :project AND r.parent_id IS NULL AND r.deleted_at IS NULL
  UNION ALL
  SELECT c.id, t.ord || (c.sort_key COLLATE "C") FROM shasmi.boq_nodes c JOIN t ON c.parent_id = t.id
   WHERE c.org_id = :org AND c.project_id = :project AND c.deleted_at IS NULL
)
SELECT n.id AS node_id, n.ref_code AS ref, n.description, n.unit, w.line_count
  FROM shasmi.boq_nodes n
  JOIN t ON t.id = n.id
  JOIN (SELECT boq_item_id, count(*) AS line_count FROM shasmi.boq_worksheet_lines
         WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL GROUP BY boq_item_id) w
    ON w.boq_item_id = n.id
 WHERE n.node_type = 'ITEM'
 ORDER BY t.ord LIMIT :limit OFFSET :offset
""")


def master_project(s: Session, org: UUID) -> dict[str, Any] | None:
    """The org's company template (oldest live MASTER project the caller can see): id and currency."""
    return first_row(s, _MASTER, {"org": org})


def project_resources(s: Session, org: UUID, project: UUID) -> list[dict[str, Any]]:
    """Every live resource of a project, by code."""
    return all_rows(s, _RESOURCES, {"org": org, "project": project})


def project_recipes(s: Session, org: UUID, project: UUID) -> list[dict[str, Any]]:
    """Every live recipe line of a project with its child's code, by parent then order."""
    return all_rows(s, _RECIPES, {"org": org, "project": project})


def resource_set_source(s: Session, org: UUID, rid: UUID, source: str, master: UUID | None) -> None:
    """Record where a resource's rate came from (MASTER with the library resource, or MANUAL)."""
    s.execute(_SET_SOURCE, {"id": rid, "org": org, "source": source, "master": master})


def rate_history_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Keep a resource's previous rate (id, org, resource, rate, valid_from, source, note)."""
    s.execute(_HISTORY, row)


def promotion_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Submit a promotion (id, org, project = MASTER, resource, hash, by, at, reason, source, code, rate)."""
    s.execute(_PROMO_INSERT, row)


def promotion_get(s: Session, org: UUID, pid: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """One promotion with the library resource of the same code (locked FOR UPDATE when asked)."""
    return first_row(s, _PROMO_LOCK if lock else _PROMO_GET, {"org": org, "id": pid})


def promotion_list(
    s: Session, org: UUID, state: str | None, *, limit: int, offset: int
) -> list[dict[str, Any]]:
    """Promotions newest first, optionally of one state."""
    params = {"org": org, "state": state or "", "limit": limit, "offset": offset}
    return all_rows(s, _PROMO_LIST, params)


def promotions_pending_from(s: Session, org: UUID, project: UUID) -> list[dict[str, Any]]:
    """Waiting promotions of resources in a project (locked): id, subject_id, subject_hash."""
    return all_rows(s, _PROMO_PENDING, {"org": org, "project": project})


def promotions_set_stale(s: Session, org: UUID, ids: list[UUID]) -> None:
    """Mark waiting promotions STALE (their resource changed after the request)."""
    if ids:
        s.execute(_PROMO_STALE, {"org": org, "ids": ids})


# registry-allow-duplicate: thin paged read like approval_list, different statement
def rate_analysis_items(
    s: Session, org: UUID, project: UUID, *, limit: int, offset: int
) -> list[dict[str, Any]]:
    """Items with live worksheet lines in tree order: node_id, ref, description, unit, line_count."""
    return all_rows(s, _RA_ITEMS, {"org": org, "project": project, "limit": limit, "offset": offset})
