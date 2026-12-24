"""Load what require() needs, inside the request's transaction (RLS: the caller sees only their org)."""

from __future__ import annotations

from datetime import time
from ipaddress import ip_network
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.platform.authz.admin import scope_resource
from shasmi.platform.authz.grants import Grant, Resource, effective_keys
from shasmi.platform.authz.policies import Policy

__all__ = [
    "load_epoch",
    "load_grants",
    "load_membership",
    "load_policies",
    "load_support_scope",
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
   AND a.valid_from <= now() AND (a.valid_until IS NULL OR a.valid_until > now())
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
   AND d.valid_until > now()
""")
_POLICIES = text("""
SELECT id, name, effect, applies_role_id, applies_audience, allowed_cidrs::text[] AS cidrs,
       require_registered_device, require_aal2, allowed_days, allowed_from, allowed_to, allow_offline
  FROM shasmi.access_policies WHERE org_id = :org AND enabled AND deleted_at IS NULL
""")
_MEMBERSHIP = text(
    "SELECT org_role, status FROM shasmi.org_memberships WHERE org_id = :org AND user_id = :user"
)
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


def _own_grants(s: Session, org: UUID, user: UUID) -> list[Grant]:
    rows = s.execute(_GRANTS, {"org": org, "user": user}).all()
    return [_grant(org, r, frozenset(r.perms), role=r.role_id) for r in rows]


def load_grants(s: Session, org: UUID, user: UUID) -> tuple[Grant, ...]:
    """Live role assignments plus live delegations (each delegation lends only keys its giver holds there)."""
    grants = _own_grants(s, org, user)
    for d in s.execute(_DELEGATIONS, {"org": org, "user": user}).all():
        lent = _grant(org, d, frozenset(d.permission_keys), role=None, by=d.from_user_id)
        held = effective_keys(_own_grants(s, org, d.from_user_id), scope_resource(lent))
        if held & lent.permissions:
            grants.append(_grant(org, d, held & lent.permissions, role=None, by=d.from_user_id))
    return tuple(grants)


def load_policies(s: Session, org: UUID) -> tuple[Policy, ...]:
    """Enabled context rules for the org."""
    out = []
    for r in s.execute(_POLICIES, {"org": org}).all():
        out.append(
            Policy(
                id=r.id,
                name=r.name,
                effect=r.effect,
                applies_role_id=r.applies_role_id,
                applies_audience=r.applies_audience,
                allowed_cidrs=tuple(ip_network(c) for c in (r.cidrs or ())),
                require_registered_device=r.require_registered_device,
                require_aal2=r.require_aal2,
                allowed_days=tuple(r.allowed_days or ()),
                allowed_from=r.allowed_from if isinstance(r.allowed_from, time) else None,
                allowed_to=r.allowed_to if isinstance(r.allowed_to, time) else None,
                allow_offline=r.allow_offline,
            )
        )
    return tuple(out)


def load_membership(s: Session, org: UUID, user: UUID) -> tuple[str, str] | None:
    """(org_role, status) or None."""
    row = s.execute(_MEMBERSHIP, {"org": org, "user": user}).first()
    return (row.org_role, row.status) if row else None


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
