"""SQL for the company MFA rules, exceptions and lost-factor resets (migration 0014).

Runs in the caller's unit of work under RLS; the tables also refuse writes from an aal1 transaction.
Changes to rules and exceptions land in authz_change_log by trigger and bump the authz epoch.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.adapters.db._unique import insert_unique

__all__ = [
    "exception_get",
    "exception_insert",
    "exception_list",
    "exception_revoke",
    "policy_get",
    "policy_insert",
    "policy_list",
    "policy_tombstone",
    "policy_update",
    "recovery_insert",
    "recovery_list",
    "recovery_support_approve",
    "support_checks",
    "target_exists",
]

_POLICIES = text("""
SELECT p.id, p.target_kind, p.target_id, p.setting, p.grace_days, p.created_by, p.created_at, p.version,
       CASE p.target_kind WHEN 'UNIT' THEN u.name WHEN 'ROLE' THEN r.name WHEN 'USER' THEN us.name
            ELSE o.name END AS target_name
  FROM shasmi.mfa_policies p
  JOIN shasmi.orgs o ON o.id = p.org_id
  LEFT JOIN shasmi.org_units u ON p.target_kind = 'UNIT' AND u.id = p.target_id AND u.org_id = p.org_id
  LEFT JOIN shasmi.roles r ON p.target_kind = 'ROLE' AND r.id = p.target_id AND r.org_id = p.org_id
  LEFT JOIN shasmi.users us ON p.target_kind = 'USER' AND us.id = p.target_id
 WHERE p.org_id = :org AND p.deleted_at IS NULL AND (CAST(:id AS uuid) IS NULL OR p.id = :id)
 ORDER BY CASE p.target_kind WHEN 'ORG' THEN 0 WHEN 'UNIT' THEN 1 WHEN 'ROLE' THEN 2 ELSE 3 END,
          p.created_at, p.id
 LIMIT :limit OFFSET :offset
""")
_POLICY_LOCK = text(
    "SELECT id FROM shasmi.mfa_policies WHERE id = :id AND org_id = :org AND deleted_at IS NULL FOR UPDATE"
)
_POLICY_INSERT = text("""
INSERT INTO shasmi.mfa_policies (id, org_id, target_kind, target_id, setting, grace_days, created_by,
       created_at)
VALUES (:id, :org, :target_kind, :target_id, :setting, :grace_days, :created_by, :created_at)
""")
_POLICY_UPDATE = text("""
UPDATE shasmi.mfa_policies SET setting = :setting, grace_days = :grace_days, version = version + 1
 WHERE id = :id AND org_id = :org AND deleted_at IS NULL
""")
_POLICY_TOMB = text("""
UPDATE shasmi.mfa_policies SET deleted_at = :at, version = version + 1
 WHERE id = :id AND org_id = :org AND deleted_at IS NULL
""")
_TARGETS = {
    "UNIT": text("SELECT 1 FROM shasmi.org_units WHERE org_id = :org AND id = :id"),
    "ROLE": text("SELECT 1 FROM shasmi.roles WHERE org_id = :org AND id = :id"),
    "USER": text("SELECT 1 FROM shasmi.org_memberships WHERE org_id = :org AND user_id = :id"),
}
_EXCEPTIONS = text("""
SELECT e.id, e.user_id, u.name AS user_name, e.reason, e.granted_by, e.created_at, e.expires_at,
       e.revoked_at, e.version
  FROM shasmi.mfa_exceptions e JOIN shasmi.users u ON u.id = e.user_id
 WHERE e.org_id = :org AND e.deleted_at IS NULL AND (CAST(:id AS uuid) IS NULL OR e.id = :id)
   AND (:live = false OR (e.revoked_at IS NULL AND e.expires_at > :now))
 ORDER BY (e.revoked_at IS NULL AND e.expires_at > :now) DESC, e.expires_at DESC, e.id
 LIMIT :limit OFFSET :offset
""")
_EXCEPTION_INSERT = text("""
INSERT INTO shasmi.mfa_exceptions (id, org_id, user_id, reason, granted_by, created_at, expires_at)
VALUES (:id, :org, :user_id, :reason, :granted_by, :created_at, :expires_at)
""")
_EXCEPTION_REVOKE = text("""
UPDATE shasmi.mfa_exceptions SET revoked_at = :at, revoked_by = :by, version = version + 1
 WHERE id = :id AND org_id = :org AND revoked_at IS NULL AND deleted_at IS NULL
""")
_RECOVERIES = text("""
SELECT id, user_id, method, reason, evidence_ref, status, requested_by, approved_by, approved_at, created_at,
       version
  FROM shasmi.mfa_recovery_requests
 WHERE org_id = :org AND deleted_at IS NULL AND (CAST(:id AS uuid) IS NULL OR id = :id)
 ORDER BY created_at DESC, id LIMIT :limit OFFSET :offset
""")
_SUPPORT_CHECKS = text("""
SELECT id, user_id, method, reason, evidence_ref, status, requested_by, approved_by, approved_at, created_at,
       version
  FROM shasmi.mfa_recovery_requests
 WHERE org_id = :org AND deleted_at IS NULL AND method = 'SUPPORT_CHECK' AND status = 'PENDING'
 ORDER BY created_at, id LIMIT :limit OFFSET :offset
""")
_SUPPORT_APPROVE = text("""
UPDATE shasmi.mfa_recovery_requests SET status = 'APPROVED', approved_by = :by, approved_at = :at,
       version = version + 1
 WHERE org_id = :org AND id = :id AND method = 'SUPPORT_CHECK' AND status = 'PENDING' AND deleted_at IS NULL
RETURNING id
""")
_RECOVERY_INSERT = text("""
INSERT INTO shasmi.mfa_recovery_requests (id, org_id, user_id, method, reason, evidence_ref, status,
       requested_by, approved_by, approved_at, created_at)
VALUES (:id, :org, :user_id, :method, :reason, :evidence_ref, :status, :requested_by, :approved_by,
        :approved_at, :created_at)
""")


def _page(params: dict[str, Any], limit: int, offset: int) -> dict[str, Any]:
    return params | {"limit": limit, "offset": offset}


def policy_list(s: Session, org: UUID, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """MFA rules: company first, then branches, roles and people."""
    return all_rows(s, _POLICIES, _page({"org": org, "id": None}, limit, offset))


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def policy_get(s: Session, org: UUID, pid: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """One live MFA rule."""
    if lock and s.execute(_POLICY_LOCK, {"org": org, "id": pid}).first() is None:
        return None
    return first_row(s, _POLICIES, _page({"org": org, "id": pid}, 1, 0))


def policy_insert(s: Session, row: dict[str, Any]) -> bool:
    """Add an MFA rule; False when the target already has one."""
    return insert_unique(s, _POLICY_INSERT, row)


def policy_update(s: Session, org: UUID, pid: UUID, values: dict[str, Any]) -> None:
    """Change a rule's setting and grace days (values: setting, grace_days)."""
    params = {"setting": values["setting"], "grace_days": int(values["grace_days"])}
    s.execute(_POLICY_UPDATE, params | {"org": org, "id": pid})


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def policy_tombstone(s: Session, org: UUID, pid: UUID, at: Any) -> None:
    """Remove a rule."""
    s.execute(_POLICY_TOMB, {"org": org, "id": pid, "at": at})


def target_exists(s: Session, org: UUID, kind: str, tid: UUID) -> bool:
    """The branch, role or member a rule names exists in this company (the company itself always does)."""
    stmt = _TARGETS.get(kind)
    return tid == org if stmt is None else s.execute(stmt, {"org": org, "id": tid}).first() is not None


def exception_list(
    s: Session, org: UUID, now: datetime, *, live: bool = False, page: tuple[int, int] = (100, 0)
) -> list[dict[str, Any]]:
    """MFA exceptions, live (at `now`, the app's clock-port time) first; page = (limit, offset)."""
    return all_rows(s, _EXCEPTIONS, _page({"org": org, "id": None, "live": live, "now": now}, *page))


def exception_get(s: Session, org: UUID, eid: UUID, now: datetime) -> dict[str, Any] | None:
    """One MFA exception."""
    return first_row(s, _EXCEPTIONS, _page({"org": org, "id": eid, "live": False, "now": now}, 1, 0))


def exception_insert(s: Session, row: dict[str, Any]) -> None:
    """Excuse one person until expires_at."""
    s.execute(_EXCEPTION_INSERT, row)


def exception_revoke(s: Session, org: UUID, eid: UUID, by: UUID, at: Any) -> bool:
    """End an exception early; False when it was already revoked."""
    result: Any = s.execute(_EXCEPTION_REVOKE, {"org": org, "id": eid, "by": by, "at": at})
    return bool(result.rowcount == 1)


def recovery_insert(s: Session, row: dict[str, Any]) -> dict[str, Any] | None:
    """Record a lost-factor reset and return it."""
    s.execute(_RECOVERY_INSERT, row)
    return first_row(s, _RECOVERIES, _page({"org": row["org"], "id": row["id"]}, 1, 0))


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def recovery_list(s: Session, org: UUID, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """Lost-factor resets, newest first."""
    return all_rows(s, _RECOVERIES, _page({"org": org, "id": None}, limit, offset))


def support_checks(s: Session, org: UUID, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """Lost-factor resets waiting for Shasmi support's identity check, oldest first."""
    return all_rows(s, _SUPPORT_CHECKS, _page({"org": org}, limit, offset))


def recovery_support_approve(s: Session, org: UUID, rid: UUID, by: UUID, at: Any) -> dict[str, Any] | None:
    """Mark a pending support check approved by `by`; the row, or None when it isn't pending."""
    if s.execute(_SUPPORT_APPROVE, {"org": org, "id": rid, "by": by, "at": at}).first() is None:
        return None
    return first_row(s, _RECOVERIES, _page({"org": org, "id": rid}, 1, 0))
