"""SQL for the company admin area: members, invitations, roles, branches, grants, delegations, access
rules, devices, support grants, approval limits, settings and the permission change log.

Every statement runs in the caller's unit of work under RLS (org isolation + active membership). The
database keeps the floor: Owner rules live in shasmi_priv.change_membership, role SoD/audience/built-in
rules and no self-grants in the guard triggers, and every change lands in authz_change_log by trigger.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.adapters.db._unique import insert_unique
from shasmi.core.problems import ProblemType, ShasmiError

__all__ = [
    "assignment_get",
    "assignment_insert",
    "assignment_list",
    "assignment_revoke",
    "audit_events",
    "change_log",
    "delegation_get",
    "delegation_insert",
    "delegation_list",
    "delegation_revoke",
    "device_get",
    "device_list",
    "device_set",
    "guarded",
    "invitation_insert",
    "invitation_list",
    "invitation_revoke",
    "limit_get",
    "limit_insert",
    "limit_list",
    "limit_update",
    "live_assignments",
    "live_delegations",
    "member_candidates",
    "member_get",
    "member_list",
    "member_tiers",
    "membership_change",
    "org_get",
    "policy_get",
    "policy_insert",
    "policy_list",
    "policy_tombstone",
    "policy_update",
    "project_directory",
    "project_list",
    "project_move",
    "revoke_all_for",
    "role_delete",
    "role_get",
    "role_insert",
    "role_list",
    "role_set_permissions",
    "role_update",
    "settings_get",
    "settings_update",
    "sso_list",
    "support_get",
    "support_insert",
    "support_list",
    "support_live",
    "support_revoke",
    "unit_get",
    "unit_insert",
    "unit_list",
    "unit_tombstone",
    "unit_update",
    "unit_use",
]

_DB_REFUSED = frozenset({"42501", "P0001", "23514"})  # guard trigger, change_membership, check constraint
_IN_USE = "23503"  # foreign key: still referenced


def guarded(s: Session, run: Any, in_use: str = "Still in use") -> Any:
    """Run a write in a savepoint and turn a database refusal into a 403/409 the caller can read.

    The guard triggers and shasmi_priv functions raise plain-language messages (no row data)."""
    try:
        with s.begin_nested():
            return run()
    except DBAPIError as exc:
        state = getattr(exc.orig, "sqlstate", None)
        msg = str(getattr(getattr(exc.orig, "diag", None), "message_primary", "") or "")
        if state == _IN_USE:
            raise ShasmiError(ProblemType.CONFLICT_LOCKED, in_use) from None
        if state in _DB_REFUSED:
            raise ShasmiError(ProblemType.AUTHZ_DENIED, "Not allowed", msg[:200]) from None
        raise


def _page(limit: int, offset: int) -> dict[str, int]:
    return {"limit": limit, "offset": offset}


def _many(s: Session, stmt: Any, org: UUID, page: tuple[int, int], **params: Any) -> list[dict[str, Any]]:
    """A page of a list statement that also takes :id (None lists all)."""
    return all_rows(s, stmt, {"org": org, "id": None} | params | _page(*page))


def _one(
    s: Session, stmt: Any, org: UUID, rid: UUID, lock: Any = None, **params: Any
) -> dict[str, Any] | None:
    """One row of a list statement by id; `lock` (a FOR UPDATE statement) is taken first when given."""
    if lock is not None and s.execute(lock, {"org": org, "id": rid}).first() is None:
        return None
    rows = all_rows(s, stmt, {"org": org, "id": rid} | params | _page(1, 0))
    return rows[0] if rows else None


def _changed(result: Any) -> bool:
    """Exactly one row was changed."""
    return bool(result.rowcount == 1)


# ---- org, members, invitations ------------------------------------------------------------------
_ORG = text("""
SELECT o.id, o.name, o.currency, o.tier, o.slug, o.single_membership,
       (SELECT count(*) FROM shasmi.org_memberships m WHERE m.org_id = o.id
       AND m.status = 'ACTIVE') AS active_members
  FROM shasmi.orgs o WHERE o.id = :org
""")
_MEMBERS = text("""
SELECT u.id AS user_id, u.name, u.email, m.org_role AS tier, m.status, m.joined_at,
       (SELECT count(*) FROM shasmi.role_assignments a
         WHERE a.org_id = m.org_id AND a.user_id = m.user_id AND a.revoked_at IS NULL
         AND a.deleted_at IS NULL AND a.valid_from <= now() AND (a.valid_until IS NULL
         OR a.valid_until > now())) AS live_grants
  FROM shasmi.org_memberships m JOIN shasmi.users u ON u.id = m.user_id
 WHERE m.org_id = :org AND (CAST(:status AS text) IS NULL OR m.status = :status)
   AND (CAST(:q AS text) IS NULL OR u.name ILIKE '%' || :q || '%' OR u.email ILIKE '%' || :q || '%')
 ORDER BY lower(u.name), u.id LIMIT :limit OFFSET :offset
""")
_MEMBER = text("""
SELECT u.id AS user_id, u.name, u.email, m.org_role AS tier, m.status, m.joined_at,
       (SELECT count(*) FROM shasmi.role_assignments a
         WHERE a.org_id = m.org_id AND a.user_id = m.user_id AND a.revoked_at IS NULL AND a.deleted_at IS NULL
           AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now())) AS live_grants
  FROM shasmi.org_memberships m JOIN shasmi.users u ON u.id = m.user_id
 WHERE m.org_id = :org AND m.user_id = :user
""")
_CANDIDATES = text(r"""
SELECT u.id AS user_id, u.name, u.email
  FROM shasmi.org_memberships m JOIN shasmi.users u ON u.id = m.user_id
 WHERE m.org_id = :org AND m.status = 'ACTIVE' AND u.is_active
   AND (u.name ILIKE :pattern ESCAPE '\' OR u.email ILIKE :pattern ESCAPE '\')
 ORDER BY lower(u.name), u.id LIMIT :limit
""")
_TIERS = text(
    "SELECT user_id, org_role AS tier FROM shasmi.org_memberships WHERE org_id = :org AND status = 'ACTIVE'"
)
_CHANGE = text("SELECT shasmi_priv.change_membership(:org, :user, :tier, :status)")
_INVITES = text("""
SELECT i.id, i.email, i.org_role AS tier, i.invited_by, u.name AS invited_by_name, i.expires_at
  FROM shasmi.invitations i LEFT JOIN shasmi.users u ON u.id = i.invited_by
 WHERE i.org_id = :org AND i.accepted_at IS NULL AND i.deleted_at IS NULL
 ORDER BY i.expires_at DESC, i.id LIMIT :limit OFFSET :offset
""")
_INVITE = text("""
INSERT INTO shasmi.invitations (id, org_id, email, org_role, token_hash, invited_by, expires_at)
VALUES (:id, :org, :email, :tier, :hash, :by, :expires)
""")
_UNINVITE = text("""
UPDATE shasmi.invitations SET deleted_at = :at
 WHERE id = :id AND org_id = :org AND accepted_at IS NULL AND deleted_at IS NULL
""")


def org_get(s: Session, org: UUID) -> dict[str, Any] | None:
    """The org's name, tier (SHARED/SUBDOMAIN/DEDICATED), company code and active member count."""
    return first_row(s, _ORG, {"org": org})


def member_list(s: Session, org: UUID, flt: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Members with their tier, status and number of live grants (flt: status, q, limit, offset)."""
    p = {"status": None, "q": None, "limit": 50, "offset": 0} | dict(flt)
    return all_rows(s, _MEMBERS, p | {"org": org})


def member_get(s: Session, org: UUID, user: UUID) -> dict[str, Any] | None:
    """One member (any status)."""
    return first_row(s, _MEMBER, {"org": org, "user": user})


def member_candidates(s: Session, org: UUID, q: str, limit: int = 20) -> list[dict[str, Any]]:
    """Active members whose name or email contains `q` (LIKE wildcards in q are taken literally)."""
    safe = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return all_rows(s, _CANDIDATES, {"org": org, "pattern": f"%{safe}%", "limit": limit})


def member_tiers(s: Session, org: UUID) -> dict[UUID, str]:
    """user_id -> tier for every ACTIVE member."""
    return {r["user_id"]: r["tier"] for r in all_rows(s, _TIERS, {"org": org})}


def membership_change(s: Session, org: UUID, user: UUID, tier: str, status: str) -> None:
    """Change tier and status through shasmi_priv.change_membership (Owner rules enforced there)."""
    guarded(s, lambda: s.execute(_CHANGE, {"org": org, "user": user, "tier": tier, "status": status}))


def invitation_list(s: Session, org: UUID, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """Open invitations (not accepted, not withdrawn)."""
    return all_rows(s, _INVITES, {"org": org} | _page(limit, offset))


def invitation_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Store an invitation (only the token's hash is kept)."""
    s.execute(_INVITE, row)


def invitation_revoke(s: Session, org: UUID, iid: UUID, at: Any) -> bool:
    """Withdraw an open invitation; False when there is none."""
    return _changed(s.execute(_UNINVITE, {"org": org, "id": iid, "at": at}))


# ---- roles --------------------------------------------------------------------------------------
_ROLES = text("""
SELECT r.id, r.key, r.name, r.audience, r.is_system, r.version,
       coalesce(array_agg(rp.permission_key ORDER BY rp.permission_key)
                FILTER (WHERE rp.permission_key IS NOT NULL), '{}') AS permissions,
       (SELECT count(*) FROM shasmi.role_assignments a WHERE a.org_id = r.org_id AND a.role_id = r.id
           AND a.revoked_at IS NULL AND a.deleted_at IS NULL AND a.valid_from <= now()
           AND (a.valid_until IS NULL OR a.valid_until > now())) AS live_grants
  FROM shasmi.roles r LEFT JOIN shasmi.role_permissions rp ON rp.role_id = r.id
 WHERE r.org_id = :org AND (CAST(:id AS uuid) IS NULL OR r.id = :id)
 GROUP BY r.id ORDER BY r.is_system DESC, lower(r.name), r.id LIMIT :limit OFFSET :offset
""")
_ROLE_LOCK = text("SELECT id FROM shasmi.roles WHERE id = :id AND org_id = :org FOR UPDATE")
_ROLE_INSERT = text("""
INSERT INTO shasmi.roles (id, org_id, key, name, audience) VALUES (:id, :org, :key, :name, :audience)
""")
_ROLE_UPDATE = text(
    "UPDATE shasmi.roles SET name = :name, version = version + 1 WHERE id = :id AND org_id = :org"
)
_PERMS_CLEAR = text("DELETE FROM shasmi.role_permissions WHERE role_id = :id AND org_id = :org")
_PERM_ADD = text(
    "INSERT INTO shasmi.role_permissions (role_id, permission_key, org_id) VALUES (:id, :key, :org)"
)
_ROLE_DELETE = text("DELETE FROM shasmi.roles WHERE id = :id AND org_id = :org AND NOT is_system")


def role_list(s: Session, org: UUID, *, limit: int = 200, offset: int = 0) -> list[dict[str, Any]]:
    """Roles with their permission keys and live grant count (built-ins first)."""
    return _many(s, _ROLES, org, (limit, offset))


def role_get(s: Session, org: UUID, rid: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """One role with its keys; `lock` takes the row lock first (edits)."""
    return _one(s, _ROLES, org, rid, _ROLE_LOCK if lock else None)


def role_insert(s: Session, row: Mapping[str, Any]) -> bool:
    """Insert a custom role; False when the key is taken."""
    return insert_unique(s, _ROLE_INSERT, row)


def role_update(s: Session, org: UUID, rid: UUID, name: str) -> None:
    """Rename a role and bump its version."""
    s.execute(_ROLE_UPDATE, {"org": org, "id": rid, "name": name})


def role_set_permissions(s: Session, org: UUID, rid: UUID, keys: Sequence[str]) -> None:
    """Replace a role's keys (the guard trigger refuses SoD pairs, external misfits and built-ins)."""

    def run() -> None:
        s.execute(_PERMS_CLEAR, {"org": org, "id": rid})
        for k in sorted(set(keys)):
            s.execute(_PERM_ADD, {"org": org, "id": rid, "key": k})

    guarded(s, run)


def role_delete(s: Session, org: UUID, rid: UUID) -> None:
    """Delete a custom role nobody was ever given (409 while grants, limits or rules name it)."""
    guarded(
        s,
        lambda: s.execute(_ROLE_DELETE, {"org": org, "id": rid}),
        "This role has been given to people or is named by a rule or limit",
    )


# ---- branches (org_units) and projects ------------------------------------------------------------
_UNITS = text("""
SELECT u.id, u.path::text AS path, u.name, u.version,
       nullif(extensions.subpath(u.path, 0, extensions.nlevel(u.path) - 1)::text, '') AS parent_path,
       (SELECT count(*) FROM shasmi.unit_projects up WHERE up.org_id = u.org_id
       AND up.unit_id = u.id) AS projects
  FROM shasmi.org_units u
 WHERE u.org_id = :org AND u.deleted_at IS NULL AND (CAST(:id AS uuid) IS NULL OR u.id = :id)
 ORDER BY u.path LIMIT :limit OFFSET :offset
""")
_UNIT_LOCK = text(
    "SELECT id FROM shasmi.org_units WHERE id = :id AND org_id = :org AND deleted_at IS NULL FOR UPDATE"
)
_UNIT_INSERT = text("""
INSERT INTO shasmi.org_units (id, org_id, path, name) VALUES (:id, :org, CAST(:path AS extensions.ltree),
   :name)
""")
_UNIT_UPDATE = text(
    "UPDATE shasmi.org_units SET name = :name, version = version + 1 WHERE id = :id AND org_id = :org"
)
_UNIT_USE = text("""
SELECT (SELECT count(*) FROM shasmi.org_units c WHERE c.org_id = u.org_id AND c.deleted_at IS NULL
           AND c.path OPERATOR(extensions.<@) u.path AND c.id <> u.id) AS children,
       (SELECT count(*) FROM shasmi.unit_projects up WHERE up.org_id = u.org_id
       AND up.unit_id = u.id) AS projects,
       (SELECT count(*) FROM shasmi.role_assignments a WHERE a.org_id = u.org_id AND a.scope_kind = 'UNIT'
           AND a.scope_id = u.id AND a.revoked_at IS NULL AND a.deleted_at IS NULL
           AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now())) AS grants
  FROM shasmi.org_units u WHERE u.id = :id AND u.org_id = :org
""")
_UNIT_TOMB = text(
    "UPDATE shasmi.org_units SET deleted_at = :at, version = version + 1 WHERE id = :id AND org_id = :org"
)
_PROJECTS = text("""
SELECT p.id, p.code, p.name, p.unit_id, p.archived_at, p.version FROM shasmi.projects p
 WHERE p.org_id = :org AND p.deleted_at IS NULL AND (CAST(:id AS uuid) IS NULL OR p.id = :id)
 ORDER BY p.code, p.id LIMIT :limit OFFSET :offset
""")
_DIRECTORY = text("SELECT id, code, name, unit_id, archived_at, version FROM shasmi_priv.project_directory()")
_MOVE = text(
    "UPDATE shasmi.projects SET unit_id = :unit, version = version + 1 WHERE id = :id AND org_id = :org"
)


def unit_list(s: Session, org: UUID, *, limit: int = 500, offset: int = 0) -> list[dict[str, Any]]:
    """The branch tree in path order, with each branch's project count."""
    return _many(s, _UNITS, org, (limit, offset))


def unit_get(s: Session, org: UUID, uid: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """One live branch."""
    return _one(s, _UNITS, org, uid, _UNIT_LOCK if lock else None)


def unit_insert(s: Session, row: Mapping[str, Any]) -> bool:
    """Add a branch; False when the path is taken."""
    return insert_unique(s, _UNIT_INSERT, row)


def unit_update(s: Session, org: UUID, uid: UUID, name: str) -> None:
    """Rename a branch."""
    s.execute(_UNIT_UPDATE, {"org": org, "id": uid, "name": name})


def unit_use(s: Session, org: UUID, uid: UUID) -> dict[str, int]:
    """How many live sub-branches, projects and grants hang off a branch."""
    row = first_row(s, _UNIT_USE, {"org": org, "id": uid}) or {}
    return {k: int(row.get(k) or 0) for k in ("children", "projects", "grants")}


def unit_tombstone(s: Session, org: UUID, uid: UUID, at: Any) -> None:
    """Remove an empty branch (tombstone)."""
    s.execute(_UNIT_TOMB, {"org": org, "id": uid, "at": at})


def project_list(
    s: Session, org: UUID, *, pid: UUID | None = None, limit: int = 200, offset: int = 0
) -> list[dict[str, Any]]:
    """Projects the caller can see (RLS), with their branch."""
    return all_rows(s, _PROJECTS, {"org": org, "id": pid} | _page(limit, offset))


def project_directory(s: Session) -> list[dict[str, Any]]:
    """Every project's id, code, name and branch, for an active Owner or Admin (empty for anyone else)."""
    return all_rows(s, _DIRECTORY, {})


def project_move(s: Session, org: UUID, pid: UUID, unit: UUID | None) -> None:
    """Put a project in a branch (None: the company itself); the unit_projects index follows by trigger."""
    s.execute(_MOVE, {"org": org, "id": pid, "unit": unit})


# ---- role assignments and delegations -------------------------------------------------------------
_ASSIGNMENTS = text("""
SELECT x.id, x.user_id, u.name AS user_name, x.role_id, r.name AS role_name, r.audience, x.scope_kind,
   x.scope_id,
       CASE x.scope_kind WHEN 'ORG' THEN o.name WHEN 'UNIT' THEN su.name
                  WHEN 'PROJECT' THEN sp.code || ' ' || sp.name END AS scope_label, x.valid_from,
                  x.valid_until, x.granted_by, g.name AS granted_by_name,
       x.reason, x.revoked_at, x.revoked_by
  FROM shasmi.role_assignments x
  JOIN shasmi.roles r ON r.id = x.role_id AND r.org_id = x.org_id
  JOIN shasmi.orgs o ON o.id = x.org_id
  LEFT JOIN shasmi.users u ON u.id = x.user_id
  LEFT JOIN shasmi.users g ON g.id = x.granted_by
  LEFT JOIN shasmi.org_units su ON x.scope_kind = 'UNIT' AND su.id = x.scope_id AND su.org_id = x.org_id
  LEFT JOIN shasmi.projects sp ON x.scope_kind = 'PROJECT' AND sp.id = x.scope_id AND sp.org_id = x.org_id
 WHERE x.org_id = :org AND x.deleted_at IS NULL
   AND (CAST(:id AS uuid) IS NULL OR x.id = :id)
   AND (CAST(:user AS uuid) IS NULL OR x.user_id = :user)
   AND (CAST(:role AS uuid) IS NULL OR x.role_id = :role)
   AND (CAST(:scope AS uuid) IS NULL OR x.scope_id = :scope)
   AND (:revoked OR x.revoked_at IS NULL)
 ORDER BY x.revoked_at NULLS FIRST, x.valid_from DESC, x.id LIMIT :limit OFFSET :offset
""")
_ASSIGN = text("""
INSERT INTO shasmi.role_assignments (id, org_id, user_id, role_id, scope_kind, scope_id, valid_from,
   valid_until,
       granted_by, reason)
VALUES (:id, :org, :user, :role, :kind, :scope, :valid_from, :valid_until, :by, :reason)
""")
_UNASSIGN = text("""
UPDATE shasmi.role_assignments SET revoked_at = :at, revoked_by = :by
 WHERE id = :id AND org_id = :org AND revoked_at IS NULL
""")
_UNASSIGN_USER = text("""
UPDATE shasmi.role_assignments SET revoked_at = :at, revoked_by = :by
 WHERE org_id = :org AND user_id = :user AND revoked_at IS NULL
""")
_LIVE_ROWS = text("""
SELECT a.id, a.user_id, a.role_id, r.name AS role_name, r.audience, a.scope_kind, a.scope_id, a.valid_until,
       coalesce(array_agg(rp.permission_key) FILTER (WHERE rp.permission_key IS NOT NULL),
       '{}') AS permissions
  FROM shasmi.role_assignments a JOIN shasmi.roles r ON r.id = a.role_id AND r.org_id = a.org_id
  LEFT JOIN shasmi.role_permissions rp ON rp.role_id = a.role_id
 WHERE a.org_id = :org AND a.revoked_at IS NULL AND a.deleted_at IS NULL AND a.valid_from <= now()
    AND (a.valid_until IS NULL OR a.valid_until > now()) GROUP BY a.id, r.name, r.audience
""")
_DELEGATIONS = text("""
SELECT d.id, d.from_user_id, f.name AS from_name, d.to_user_id, t.name AS to_name, d.scope_kind, d.scope_id,
       d.permission_keys, d.valid_until, d.reason, d.revoked_at
  FROM shasmi.delegations d
  LEFT JOIN shasmi.users f ON f.id = d.from_user_id LEFT JOIN shasmi.users t ON t.id = d.to_user_id
 WHERE d.org_id = :org AND d.deleted_at IS NULL AND (CAST(:id AS uuid) IS NULL OR d.id = :id)
   AND (:revoked OR (d.revoked_at IS NULL AND d.valid_until > now()))
 ORDER BY d.revoked_at NULLS FIRST, d.valid_until, d.id LIMIT :limit OFFSET :offset
""")
_DELEGATE = text("""
INSERT INTO shasmi.delegations (id, org_id, from_user_id, to_user_id, scope_kind, scope_id, permission_keys,
       valid_until, reason)
VALUES (:id, :org, :from_user, :to_user, :kind, :scope, :keys, :valid_until, :reason)
""")
_UNDELEGATE = text(
    "UPDATE shasmi.delegations SET revoked_at = :at WHERE id = :id AND org_id = :org AND revoked_at IS NULL"
)
_UNDELEGATE_USER = text("""
UPDATE shasmi.delegations SET revoked_at = :at
 WHERE org_id = :org AND (to_user_id = :user OR from_user_id = :user) AND revoked_at IS NULL
""")


def assignment_list(s: Session, org: UUID, flt: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Role assignments with names and scope labels (a project the caller can't see has no label).
    flt: user, role, scope, revoked, limit, offset."""
    p = {"user": None, "role": None, "scope": None, "revoked": False, "limit": 100, "offset": 0} | dict(flt)
    return all_rows(s, _ASSIGNMENTS, p | {"org": org, "id": None})


def assignment_get(s: Session, org: UUID, aid: UUID) -> dict[str, Any] | None:
    """One assignment, revoked or not."""
    p = {"org": org, "id": aid, "user": None, "role": None, "scope": None, "revoked": True}
    rows = all_rows(s, _ASSIGNMENTS, p | _page(1, 0))
    return rows[0] if rows else None


def assignment_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Give a role on a scope (the guard trigger refuses self-grants and long external grants)."""
    guarded(s, lambda: s.execute(_ASSIGN, row))


def assignment_revoke(s: Session, org: UUID, aid: UUID, by: UUID, at: Any) -> bool:
    """Take a role back; False when it was already revoked."""
    return _changed(s.execute(_UNASSIGN, {"org": org, "id": aid, "by": by, "at": at}))


def live_assignments(s: Session, org: UUID) -> list[dict[str, Any]]:
    """Every live assignment in the org with its role's keys (access review)."""
    return all_rows(s, _LIVE_ROWS, {"org": org})


def delegation_list(
    s: Session, org: UUID, *, revoked: bool = False, limit: int = 100, offset: int = 0
) -> list[dict[str, Any]]:
    """Delegations, live first."""
    return _many(s, _DELEGATIONS, org, (limit, offset), revoked=revoked)


def live_delegations(s: Session, org: UUID) -> list[dict[str, Any]]:
    """Every live delegation in the org."""
    return delegation_list(s, org, limit=10_000)


def delegation_get(s: Session, org: UUID, did: UUID) -> dict[str, Any] | None:
    """One delegation."""
    return _one(s, _DELEGATIONS, org, did, revoked=True)


def delegation_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Lend keys on a scope for a while."""
    guarded(s, lambda: s.execute(_DELEGATE, row))


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def delegation_revoke(s: Session, org: UUID, did: UUID, at: Any) -> bool:
    """End a delegation early."""
    return _changed(s.execute(_UNDELEGATE, {"org": org, "id": did, "at": at}))


def revoke_all_for(s: Session, org: UUID, user: UUID, by: UUID, at: Any) -> None:
    """Take back every grant and delegation a removed member holds or gave."""
    s.execute(_UNASSIGN_USER, {"org": org, "user": user, "by": by, "at": at})
    s.execute(_UNDELEGATE_USER, {"org": org, "user": user, "at": at})


# ---- access rules ---------------------------------------------------------------------------------
_POLICIES = text("""
SELECT id, name, effect, applies_role_id, applies_audience, allowed_cidrs::text[] AS allowed_cidrs,
       require_registered_device, require_aal2, allowed_days, allowed_from, allowed_to, allow_offline,
       enabled,
       created_by, created_at, version FROM shasmi.access_policies
 WHERE org_id = :org AND deleted_at IS NULL AND (CAST(:id AS uuid) IS NULL OR id = :id)
 ORDER BY created_at, id LIMIT :limit OFFSET :offset
""")
_POLICY_LOCK = text(
    "SELECT id FROM shasmi.access_policies WHERE id = :id AND org_id = :org AND deleted_at IS NULL FOR UPDATE"
)
_POLICY_INSERT = text("""
INSERT INTO shasmi.access_policies (id, org_id, name, effect, applies_role_id, applies_audience,
   allowed_cidrs,
       require_registered_device, require_aal2, allowed_days, allowed_from, allowed_to, allow_offline,
       enabled,
       created_by, created_at)
VALUES (:id, :org, :name, :effect, :applies_role_id, :applies_audience, CAST(:allowed_cidrs AS cidr[]),
        :require_registered_device, :require_aal2, CAST(:allowed_days AS smallint[]), :allowed_from,
        :allowed_to,
        :allow_offline, :enabled, :created_by, :created_at)
""")
_POLICY_UPDATE = text("""
UPDATE shasmi.access_policies SET name = :name, effect = :effect, applies_role_id = :applies_role_id,
       applies_audience = :applies_audience, allowed_cidrs = CAST(:allowed_cidrs AS cidr[]),
       require_registered_device = :require_registered_device, require_aal2 = :require_aal2,
       allowed_days = CAST(:allowed_days AS smallint[]), allowed_from = :allowed_from,
       allowed_to = :allowed_to,
       allow_offline = :allow_offline, enabled = :enabled, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_POLICY_TOMB = text("""
UPDATE shasmi.access_policies SET deleted_at = :at, version = version + 1 WHERE id = :id AND org_id = :org
""")


def policy_list(s: Session, org: UUID, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """Access rules, oldest first."""
    return _many(s, _POLICIES, org, (limit, offset))


def policy_get(s: Session, org: UUID, pid: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """One live access rule."""
    return _one(s, _POLICIES, org, pid, _POLICY_LOCK if lock else None)


def policy_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Add an access rule."""
    guarded(s, lambda: s.execute(_POLICY_INSERT, row))


def policy_update(s: Session, row: Mapping[str, Any]) -> None:
    """Replace an access rule's conditions."""
    guarded(s, lambda: s.execute(_POLICY_UPDATE, row))


def policy_tombstone(s: Session, org: UUID, pid: UUID, at: Any) -> None:
    """Remove an access rule."""
    s.execute(_POLICY_TOMB, {"org": org, "id": pid, "at": at})


# ---- devices and support grants -------------------------------------------------------------------
_DEVICES = text("""
SELECT d.id, d.user_id, u.name AS user_name, d.name, d.last_online_at, d.grace_until, d.approved_at,
       d.approved_by, a.name AS approved_by_name, d.revoked_at
  FROM shasmi.devices d LEFT JOIN shasmi.users u ON u.id = d.user_id LEFT
     JOIN shasmi.users a ON a.id = d.approved_by
 WHERE d.org_id = :org AND (CAST(:id AS uuid) IS NULL OR d.id = :id)
   AND (CAST(:state AS text) IS NULL
        OR (:state = 'PENDING' AND d.approved_at IS NULL AND d.revoked_at IS NULL)
        OR (:state = 'APPROVED' AND d.approved_at IS NOT NULL AND d.revoked_at IS NULL)
        OR (:state = 'REVOKED' AND d.revoked_at IS NOT NULL))
 ORDER BY d.revoked_at NULLS FIRST, d.approved_at NULLS FIRST, d.last_online_at DESC, d.id
 LIMIT :limit OFFSET :offset
""")
_DEVICE_LOCK = text("SELECT id FROM shasmi.devices WHERE id = :id AND org_id = :org FOR UPDATE")
_DEVICE_APPROVE = text(
    "UPDATE shasmi.devices SET approved_at = :at, approved_by = :by WHERE id = :id AND org_id = :org"
)
_DEVICE_REVOKE = text("UPDATE shasmi.devices SET revoked_at = :at WHERE id = :id AND org_id = :org")
_SUPPORT = text("""
SELECT g.id, g.scope, g.reason, g.expires_at, g.revoked_at, g.granted_by, u.name AS granted_by_name,
       g.support_user_id
  FROM shasmi.support_access_grants g LEFT JOIN shasmi.users u ON u.id = g.granted_by
 WHERE g.org_id = :org AND (CAST(:id AS uuid) IS NULL OR g.id = :id)
 ORDER BY g.revoked_at NULLS FIRST, g.expires_at DESC, g.id LIMIT :limit OFFSET :offset
""")
_SUPPORT_INSERT = text("""
INSERT INTO shasmi.support_access_grants (id, org_id, granted_by, support_user_id, scope, reason, expires_at)
VALUES (:id, :org, :by, :support_user, :scope, :reason, :expires)
""")
_SUPPORT_REVOKE = text("""
UPDATE shasmi.support_access_grants SET revoked_at = :at WHERE id = :id AND org_id = :org
   AND revoked_at IS NULL
""")


def device_list(
    s: Session, org: UUID, *, state: str | None = None, limit: int = 100, offset: int = 0
) -> list[dict[str, Any]]:
    """Desktop devices: waiting for approval first, then approved, then revoked."""
    return _many(s, _DEVICES, org, (limit, offset), state=state)


def device_get(s: Session, org: UUID, did: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """One device."""
    return _one(s, _DEVICES, org, did, _DEVICE_LOCK if lock else None, state=None)


def device_set(s: Session, org: UUID, did: UUID, *, approve_by: UUID | None, at: Any) -> None:
    """Approve (approve_by set) or revoke a device."""
    if approve_by is not None:
        s.execute(_DEVICE_APPROVE, {"org": org, "id": did, "by": approve_by, "at": at})
    else:
        s.execute(_DEVICE_REVOKE, {"org": org, "id": did, "at": at})


def support_list(s: Session, org: UUID, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """Support grants, live first."""
    return _many(s, _SUPPORT, org, (limit, offset))


def support_get(s: Session, org: UUID, gid: UUID) -> dict[str, Any] | None:
    """One support grant."""
    return _one(s, _SUPPORT, org, gid)


def support_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Let support in until `expires`."""
    s.execute(_SUPPORT_INSERT, row)


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def support_revoke(s: Session, org: UUID, gid: UUID, at: Any) -> bool:
    """End a support grant early."""
    return _changed(s.execute(_SUPPORT_REVOKE, {"org": org, "id": gid, "at": at}))


# ---- approval limits, settings, SSO, change log ---------------------------------------------------
_LIMITS = text("""
SELECT l.id, l.role_id, r.name AS role_name, l.permission_key, l.max_amount, l.currency, l.version
  FROM shasmi.approval_limits l JOIN shasmi.roles r ON r.id = l.role_id AND r.org_id = l.org_id
 WHERE l.org_id = :org AND l.deleted_at IS NULL AND (CAST(:id AS uuid) IS NULL OR l.id = :id)
 ORDER BY lower(r.name), l.permission_key, l.id LIMIT :limit OFFSET :offset
""")
_LIMIT_INSERT = text("""
INSERT INTO shasmi.approval_limits (id, org_id, role_id, permission_key, max_amount, currency)
VALUES (:id, :org, :role, :key, :amount, :currency)
""")
_LIMIT_LOCK = text(
    "SELECT id FROM shasmi.approval_limits WHERE id = :id AND org_id = :org AND deleted_at IS NULL FOR UPDATE"
)
_LIMIT_UPDATE = text("""
UPDATE shasmi.approval_limits SET max_amount = :amount, currency = :currency, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_SETTINGS = text("""
SELECT sod_mode, mfa_required, session_idle_minutes, session_absolute_hours, offline_grace_days,
       mfa_factors, step_up_minutes, mfa_trusted_device_days, working_day_hours, version
  FROM shasmi.org_settings WHERE org_id = :org
""")
_SETTINGS_LOCK = text("SELECT version FROM shasmi.org_settings WHERE org_id = :org FOR UPDATE")
_SETTINGS_UPDATE = text("""
UPDATE shasmi.org_settings SET sod_mode = :sod_mode, mfa_required = :mfa_required,
       session_idle_minutes = :session_idle_minutes, session_absolute_hours = :session_absolute_hours,
       offline_grace_days = :offline_grace_days, mfa_factors = CAST(:mfa_factors AS text[]),
       step_up_minutes = :step_up_minutes, mfa_trusted_device_days = :mfa_trusted_device_days,
       working_day_hours = :working_day_hours, version = version + 1
 WHERE org_id = :org
""")
_SSO = text("""
SELECT p.id, p.protocol, p.provider_name, p.enabled,
       coalesce(array_agg(d.domain ORDER BY d.domain) FILTER (WHERE d.domain IS NOT NULL
       AND d.verified_at IS NOT NULL), '{}')
         AS verified_domains
  FROM shasmi.identity_providers p
  LEFT JOIN shasmi.sso_domains d ON d.identity_provider_id = p.id AND d.org_id = p.org_id
     AND d.deleted_at IS NULL
 WHERE p.org_id = :org GROUP BY p.id ORDER BY p.provider_name, p.id
""")
_AUDIT = text("""
SELECT a.id, a.at, a.actor_kind, a.actor_user_id, u.name AS actor_name, a.action, a.subject_type,
       a.subject_id, a.detail
  FROM shasmi.audit_events a LEFT JOIN shasmi.users u ON u.id = a.actor_user_id
 WHERE a.org_id = :org
   AND (CAST(:actor AS uuid) IS NULL OR a.actor_user_id = :actor)
   AND (CAST(:kind AS text) IS NULL OR a.actor_kind = :kind)
   AND (CAST(:action AS text) IS NULL OR a.action = :action OR starts_with(a.action, :action || '.'))
   AND (CAST(:since AS timestamptz) IS NULL OR a.at >= :since)
   AND (CAST(:until AS timestamptz) IS NULL OR a.at < :until)
 ORDER BY a.at DESC, a.id DESC LIMIT :limit OFFSET :offset
""")
_SUPPORT_LIVE = text("""
SELECT g.scope, g.reason, g.expires_at FROM shasmi.support_access_grants g
 WHERE g.org_id = :org AND g.revoked_at IS NULL AND g.expires_at > now()
 ORDER BY g.expires_at DESC LIMIT 1
""")
_CHANGES = text("""
SELECT c.id, c.at, c.actor_user_id, u.name AS actor_name, c.tbl, c.op, c.old_row, c.new_row
  FROM shasmi.authz_change_log c LEFT JOIN shasmi.users u ON u.id = c.actor_user_id
 WHERE c.org_id = :org AND (CAST(:tbl AS text) IS NULL OR c.tbl = :tbl)
 ORDER BY c.at DESC, c.id DESC LIMIT :limit OFFSET :offset
""")


def limit_list(s: Session, org: UUID, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
    """Approval value limits per role and approval key."""
    return _many(s, _LIMITS, org, (limit, offset))


def limit_get(s: Session, org: UUID, lid: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """One limit."""
    return _one(s, _LIMITS, org, lid, _LIMIT_LOCK if lock else None)


def limit_insert(s: Session, row: Mapping[str, Any]) -> bool:
    """Add a limit; False when that role and key already have one."""
    return insert_unique(s, _LIMIT_INSERT, row)


def limit_update(s: Session, org: UUID, lid: UUID, amount: Any, currency: str) -> None:
    """Change a limit's amount."""
    params = {"org": org, "id": lid, "amount": amount, "currency": currency}
    s.execute(_LIMIT_UPDATE, params)


def settings_get(s: Session, org: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """The org's security settings."""
    if lock and s.execute(_SETTINGS_LOCK, {"org": org}).first() is None:
        return None
    return first_row(s, _SETTINGS, {"org": org})


def settings_update(s: Session, org: UUID, row: Mapping[str, Any]) -> None:
    """Replace the security settings."""
    guarded(s, lambda: s.execute(_SETTINGS_UPDATE, dict(row) | {"org": org}))


def sso_list(s: Session, org: UUID) -> list[dict[str, Any]]:
    """Identity providers with their verified domains."""
    return all_rows(s, _SSO, {"org": org})


def audit_events(
    s: Session, org: UUID, *, filters: dict[str, Any], limit: int = 50, offset: int = 0
) -> list[dict[str, Any]]:
    """The audit trail, newest first, narrowed by actor, actor kind, action (or its prefix) and time."""
    return _many(s, _AUDIT, org, (limit, offset), **filters)


def support_live(s: Session, org: UUID) -> dict[str, Any] | None:
    """The company's live support grant (the latest ending), or None."""
    return first_row(s, _SUPPORT_LIVE, {"org": org})


def change_log(
    s: Session, org: UUID, *, tbl: str | None = None, limit: int = 50, offset: int = 0
) -> list[dict[str, Any]]:
    """The permission change log, newest first."""
    return _many(s, _CHANGES, org, (limit, offset), tbl=tbl)
