"""Load what require() needs, inside the request's transaction (RLS: the caller sees only their org)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, time
from ipaddress import ip_network
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.platform.authz.admin import scope_resource
from shasmi.platform.authz.grants import Grant, Resource, effective_keys
from shasmi.platform.authz.mfa import MfaException, MfaRule
from shasmi.platform.authz.policies import Policy
from shasmi.platform.authz.tiers import tier_grant

__all__ = [
    "device_approved",
    "load_epoch",
    "load_grants",
    "load_membership",
    "load_mfa_exceptions",
    "load_mfa_member",
    "load_mfa_rules",
    "load_policies",
    "load_support_scope",
    "policy_from_row",
    "resolve_bill",
    "resolve_package",
    "resolve_project",
]

# unit_path = the scope node's unit: the unit itself for UNIT grants, the project's unit for PROJECT,
# PACKAGE and BILL grants, so a UNIT grant above them is seen to cover them (scope-tree rule).
_GRANTS = text("""
SELECT a.role_id, a.scope_kind, a.scope_id, a.scope_project_id, a.valid_until, r.audience,
       coalesce(u.path, pu.path)::text AS unit_path,
       coalesce(array_agg(rp.permission_key) FILTER (WHERE rp.permission_key IS NOT NULL), '{}') AS perms
  FROM shasmi.role_assignments a
  JOIN shasmi.roles r ON r.id = a.role_id AND r.org_id = a.org_id
  LEFT JOIN shasmi.role_permissions rp ON rp.role_id = a.role_id
  LEFT JOIN shasmi.org_units u ON a.scope_kind = 'UNIT' AND u.id = a.scope_id AND u.org_id = a.org_id
  LEFT JOIN shasmi.unit_projects up ON up.org_id = a.org_id AND up.member_project = a.scope_project_id
  LEFT JOIN shasmi.org_units pu ON pu.id = up.unit_id AND pu.org_id = a.org_id
 WHERE a.org_id = :org AND a.user_id = :user AND a.revoked_at IS NULL AND a.deleted_at IS NULL
   AND a.valid_from <= :now AND (a.valid_until IS NULL OR a.valid_until > :now)
 GROUP BY a.id, a.role_id, a.scope_kind, a.scope_id, a.scope_project_id, a.valid_until, r.audience,
          u.path, pu.path
""")
_DELEGATIONS = text("""
SELECT d.from_user_id, d.scope_kind, d.scope_id, d.scope_project_id, d.permission_keys, d.valid_until,
       coalesce(u.path, pu.path)::text AS unit_path
  FROM shasmi.delegations d
  LEFT JOIN shasmi.org_units u ON d.scope_kind = 'UNIT' AND u.id = d.scope_id AND u.org_id = d.org_id
  LEFT JOIN shasmi.unit_projects up ON up.org_id = d.org_id AND up.member_project = d.scope_project_id
  LEFT JOIN shasmi.org_units pu ON pu.id = up.unit_id AND pu.org_id = d.org_id
 WHERE d.org_id = :org AND d.to_user_id = :user AND d.revoked_at IS NULL AND d.deleted_at IS NULL
   AND d.valid_until > :now
""")
_POLICIES = text("""
SELECT id, name, effect, applies_role_id, applies_audience, allowed_cidrs::text[] AS allowed_cidrs,
       require_registered_device, require_aal2, allowed_days, allowed_from, allowed_to, allow_offline, enabled
  FROM shasmi.access_policies WHERE org_id = :org AND enabled AND deleted_at IS NULL
""")
_MEMBERSHIP = text(
    "SELECT org_role, status FROM shasmi.org_memberships WHERE org_id = :org AND user_id = :user"
)
_MFA_RULES = text("""
SELECT p.id, p.target_kind, p.target_id, p.setting, p.grace_days, u.path::text AS unit_path
  FROM shasmi.mfa_policies p
  LEFT JOIN shasmi.org_units u ON p.target_kind = 'UNIT' AND u.id = p.target_id AND u.org_id = p.org_id
 WHERE p.org_id = :org AND p.deleted_at IS NULL
""")
_MFA_EXCEPTIONS = text("""
SELECT id, user_id, expires_at, reason FROM shasmi.mfa_exceptions
 WHERE org_id = :org AND user_id = :user AND revoked_at IS NULL AND deleted_at IS NULL
   AND expires_at > :now
""")
_MFA_MEMBER = text("""
SELECT m.joined_at, coalesce(st.mfa_required, false) AS mfa_required,
       coalesce(st.step_up_minutes, 15) AS step_up_minutes
  FROM shasmi.org_memberships m LEFT JOIN shasmi.org_settings st ON st.org_id = m.org_id
 WHERE m.org_id = :org AND m.user_id = :user
""")
_DEVICE = text("""
SELECT 1 FROM shasmi.devices
 WHERE org_id = :org AND id = :device AND user_id = :user AND approved_at IS NOT NULL AND revoked_at IS NULL
""")
_EPOCH = text("SELECT authz_epoch FROM shasmi.orgs WHERE id = :org")
_SUPPORT = text("SELECT shasmi.current_support_scope()")
_PROJECT = text("""
SELECT p.id, u.path::text AS unit_path, p.time_zone FROM shasmi.projects p
  LEFT JOIN shasmi.org_units u ON u.id = p.unit_id AND u.org_id = p.org_id
 WHERE p.id = :project AND p.org_id = :org
""")
_PACKAGE = text("SELECT project_id FROM shasmi.packages WHERE id = :package AND org_id = :org")
_BILL = text("""
SELECT b.id, b.project_id FROM shasmi.boq_nodes n
  JOIN shasmi.boq_nodes b ON b.project_id = n.project_id AND b.org_id = n.org_id AND b.node_type = 'BILL'
       AND n.path OPERATOR(extensions.<@) b.path
 WHERE n.id = :node AND n.org_id = :org
""")


def _grant(org: UUID, row: Any, perms: frozenset[str], *, role: UUID | None, by: UUID | None = None) -> Grant:
    return Grant(
        org_id=org,
        scope_kind=row.scope_kind,
        scope_id=row.scope_id,
        permissions=perms,
        role_id=role,
        audience=getattr(row, "audience", "INTERNAL"),
        unit_path=row.unit_path,
        scope_project_id=row.scope_project_id,
        valid_until=row.valid_until,
        delegated_by=by,
    )


def _own_grants(s: Session, org: UUID, user: UUID, now: datetime) -> list[Grant]:
    rows = s.execute(_GRANTS, {"org": org, "user": user, "now": now}).all()
    return [_grant(org, r, frozenset(r.perms), role=r.role_id) for r in rows]


def load_grants(s: Session, org: UUID, user: UUID, now: datetime) -> tuple[Grant, ...]:
    """Live role assignments, the org tier's admin grant (ACTIVE members only) and live delegations
    (each delegation lends only keys its giver holds there). Live at `now`, the app's clock-port time
    (not Postgres now(), which is the transaction's start), so every expiry check reads one clock."""
    grants = _own_grants(s, org, user, now)
    m = load_membership(s, org, user)
    tier = tier_grant(org, m[0]) if m is not None and m[1] == "ACTIVE" else None
    if tier is not None:
        grants.append(tier)
    for d in s.execute(_DELEGATIONS, {"org": org, "user": user, "now": now}).all():
        lent = _grant(org, d, frozenset(d.permission_keys), role=None, by=d.from_user_id)
        held = effective_keys(_own_grants(s, org, d.from_user_id, now), scope_resource(lent))
        if held & lent.permissions:
            grants.append(_grant(org, d, held & lent.permissions, role=None, by=d.from_user_id))
    return tuple(grants)


def policy_from_row(r: Mapping[str, Any]) -> Policy:
    """An access_policies row (allowed_cidrs read as text[]) as a Policy."""
    start, end = r.get("allowed_from"), r.get("allowed_to")
    return Policy(
        id=r["id"],
        name=r["name"],
        effect=r["effect"],
        applies_role_id=r.get("applies_role_id"),
        applies_audience=r.get("applies_audience"),
        allowed_cidrs=tuple(ip_network(c) for c in (r.get("allowed_cidrs") or ())),
        require_registered_device=bool(r.get("require_registered_device")),
        require_aal2=bool(r.get("require_aal2")),
        allowed_days=tuple(r.get("allowed_days") or ()),
        allowed_from=start if isinstance(start, time) else None,
        allowed_to=end if isinstance(end, time) else None,
        allow_offline=r.get("allow_offline") is not False,
        enabled=r.get("enabled") is not False,
    )


def load_policies(s: Session, org: UUID) -> tuple[Policy, ...]:
    """Enabled context rules for the org."""
    return tuple(policy_from_row(dict(r._mapping)) for r in s.execute(_POLICIES, {"org": org}).all())


def load_membership(s: Session, org: UUID, user: UUID) -> tuple[str, str] | None:
    """(org_role, status) or None."""
    row = s.execute(_MEMBERSHIP, {"org": org, "user": user}).first()
    return (row.org_role, row.status) if row else None


def load_mfa_rules(s: Session, org: UUID) -> tuple[MfaRule, ...]:
    """The company's live MFA rules (branch rules carry the branch path)."""
    return tuple(
        MfaRule(r.id, r.target_kind, r.target_id, r.setting, int(r.grace_days), r.unit_path)
        for r in s.execute(_MFA_RULES, {"org": org}).all()
    )


def load_mfa_exceptions(s: Session, org: UUID, user: UUID, now: datetime) -> tuple[MfaException, ...]:
    """The person's MFA exceptions live at `now` (the app's clock-port time)."""
    rows = s.execute(_MFA_EXCEPTIONS, {"org": org, "user": user, "now": now}).all()
    return tuple(MfaException(r.id, r.user_id, r.expires_at, r.reason) for r in rows)


def load_mfa_member(s: Session, org: UUID, user: UUID) -> tuple[datetime | None, bool, int]:
    """(joined_at, org_settings.mfa_required, step_up_minutes) for the MFA rules."""
    row = s.execute(_MFA_MEMBER, {"org": org, "user": user}).first()
    return (row.joined_at, bool(row.mfa_required), int(row.step_up_minutes)) if row else (None, False, 15)


def device_approved(s: Session, org: UUID, user: UUID, device: UUID) -> bool:
    """The caller's own device, approved by an Admin and not revoked (a registered device, design s3)."""
    return s.execute(_DEVICE, {"org": org, "user": user, "device": device}).first() is not None


def load_epoch(s: Session, org: UUID) -> int:
    """orgs.authz_epoch; bumped by trigger on every authz change (cache key)."""
    return int(s.execute(_EPOCH, {"org": org}).scalar_one_or_none() or 0)


def load_support_scope(s: Session) -> str | None:
    """READ / READ_WRITE when the caller holds a live support grant for the bound org."""
    v = s.execute(_SUPPORT).scalar_one_or_none()
    return str(v) if v else None


def resolve_project(s: Session, org: UUID, project: UUID) -> tuple[Resource, str] | None:
    """The project as a Resource (with its unit path) and its time zone; None if not visible (RLS)."""
    row = s.execute(_PROJECT, {"org": org, "project": project}).first()
    return (Resource(org, row.id, row.unit_path), row.time_zone) if row else None


def resolve_package(s: Session, org: UUID, package: UUID) -> Resource | None:
    """A package resolved through its project."""
    pid = s.execute(_PACKAGE, {"org": org, "package": package}).scalar_one_or_none()
    if pid is None:
        return None
    proj = resolve_project(s, org, pid)
    return None if proj is None else Resource(org, pid, proj[0].unit_path, package_id=package)


def resolve_bill(s: Session, org: UUID, node: UUID) -> Resource | None:
    """A BOQ node resolved to its project and the BILL that contains it."""
    row = s.execute(_BILL, {"org": org, "node": node}).first()
    if row is None:
        return None
    proj = resolve_project(s, org, row.project_id)
    return None if proj is None else Resource(org, row.project_id, proj[0].unit_path, bill_id=row.id)
