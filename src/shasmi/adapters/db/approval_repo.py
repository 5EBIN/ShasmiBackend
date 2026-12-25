"""SQL for approval requests (approval_requests, approval_contributors). The DB guard trigger re-checks
the decider's permission, four eyes, self-approval mode and value limits on every decision."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row

INSUFFICIENT_PRIVILEGE = "42501"

__all__ = [
    "approval_decide",
    "approval_get",
    "approval_insert",
    "approval_list",
    "approval_pending",
    "contributors",
    "contributors_insert",
    "mark_pending_stale",
    "project_contributors",
    "sod_mode",
]

_GET = text("""
SELECT id, project_id, subject_type, subject_id, subject_hash, subject_amount, required_permission, state,
       requested_by, requested_at, decided_by, decided_at, reason, self_approved, version
  FROM shasmi.approval_requests
 WHERE id = :id AND org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_GET_LOCKED = text("""
SELECT id, project_id, subject_type, subject_id, subject_hash, subject_amount, required_permission, state,
       requested_by, requested_at, decided_by, decided_at, reason, self_approved, version
  FROM shasmi.approval_requests
 WHERE id = :id AND org_id = :org AND project_id = :project AND deleted_at IS NULL FOR UPDATE
""")
_WHO = text("SELECT user_id FROM shasmi.approval_contributors WHERE approval_id = :id AND org_id = :org")
_LIST = text("""
SELECT id, project_id, subject_type, subject_id, subject_hash, subject_amount, required_permission, state,
       requested_by, requested_at, decided_by, decided_at, reason, self_approved, version
  FROM shasmi.approval_requests
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
 ORDER BY requested_at DESC, id DESC LIMIT :limit OFFSET :offset
""")
_PENDING = text("""
SELECT id FROM shasmi.approval_requests WHERE org_id = :org AND project_id = :project AND state = 'SUBMITTED'
   AND subject_type = :kind AND deleted_at IS NULL FOR UPDATE
""")
_INSERT = text("""
INSERT INTO shasmi.approval_requests (id, org_id, project_id, subject_type, subject_id, subject_hash,
       subject_amount, required_permission, state, requested_by, requested_at, received_at)
VALUES (:id, :org, :project, :subject_type, :subject_id, :subject_hash, :subject_amount, :required_permission,
        'SUBMITTED', :by, :at, :at)
""")
_CONTRIB = text("""
INSERT INTO shasmi.approval_contributors (approval_id, user_id, org_id) VALUES (:id, :user, :org)
ON CONFLICT DO NOTHING
""")
_DECIDE = text("""
UPDATE shasmi.approval_requests SET state = :state, decided_by = :by, decided_at = :at, reason = :reason,
       self_approved = :self_approved, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_STALE = text("""
UPDATE shasmi.approval_requests SET state = 'STALE', version = version + 1
 WHERE org_id = :org AND project_id = :project AND state = 'SUBMITTED' AND deleted_at IS NULL
   AND subject_type = 'ESTIMATE_LOCK'
""")
_PEOPLE = text("""
SELECT DISTINCT user_id FROM shasmi.change_events WHERE org_id = :org AND project_id = :project
   AND user_id IS NOT NULL AND command->>'type' NOT LIKE 'approval.%'
""")
_SOD = text("SELECT sod_mode FROM shasmi.org_settings WHERE org_id = :org")


# registry-allow-duplicate: thin read wrapper like resource_get, different table and default lock
def approval_get(
    s: Session, org: UUID, project: UUID, approval: UUID, *, lock: bool = True
) -> dict[str, Any] | None:
    """One approval request of the project (locked FOR UPDATE unless `lock` is False)."""
    return first_row(s, _GET_LOCKED if lock else _GET, {"id": approval, "org": org, "project": project})


def contributors(s: Session, org: UUID, approval: UUID) -> set[UUID]:
    """Who changed the subject before the request (they can't approve it without self-approval)."""
    return {r.user_id for r in s.execute(_WHO, {"id": approval, "org": org}).all()}


def approval_list(s: Session, org: UUID, project: UUID, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """A project's approval requests, newest first."""
    return all_rows(s, _LIST, {"org": org, "project": project, "limit": limit, "offset": offset})


def approval_pending(s: Session, org: UUID, project: UUID, kind: str) -> UUID | None:
    """The submitted request of a kind, if one is waiting."""
    row = s.execute(_PENDING, {"org": org, "project": project, "kind": kind}).first()
    return row.id if row else None


def approval_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Submit a request."""
    s.execute(_INSERT, row)


def contributors_insert(s: Session, org: UUID, approval: UUID, users: Sequence[UUID]) -> None:
    """Record who changed the subject (they can't approve it, four eyes)."""
    for u in users:
        s.execute(_CONTRIB, {"id": approval, "user": u, "org": org})


def approval_decide(s: Session, org: UUID, approval: UUID, v: Mapping[str, Any]) -> str | None:
    """Approve or reject in a savepoint; the DB guard trigger checks the decider. Returns the guard's
    reason when it refuses (SQLSTATE 42501), else None."""
    try:
        with s.begin_nested():
            s.execute(_DECIDE, dict(v) | {"id": approval, "org": org})
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != INSUFFICIENT_PRIVILEGE:
            raise
        diag = getattr(exc.orig, "diag", None)
        return str(getattr(diag, "message_primary", None) or "refused")
    return None


def mark_pending_stale(s: Session, org: UUID, project: UUID) -> None:
    """A change after submission makes a waiting estimate-lock request stale."""
    s.execute(_STALE, {"org": org, "project": project})


def project_contributors(s: Session, org: UUID, project: UUID) -> list[UUID]:
    """Everyone who has changed the project's estimate (from its change log)."""
    return [r.user_id for r in s.execute(_PEOPLE, {"org": org, "project": project}).all()]


def sod_mode(s: Session, org: UUID) -> str:
    """STRICT or SELF_APPROVE (org_settings)."""
    return str(s.execute(_SOD, {"org": org}).scalar_one_or_none() or "STRICT")
