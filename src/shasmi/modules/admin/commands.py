"""Company admin commands: members, invitations, roles, branches, grants, delegations, access rules,
devices, support grants, approval limits and security settings.

Python checks first and explains (RBAC design section 7); the database refuses again underneath
(Owner rules in shasmi_priv.change_membership, guard triggers for roles and grants, RLS). Every change
is logged by trigger in authz_change_log and, through the bus, in the hash-chained audit log.
Admin changes need a live connection: offline replays of them are refused (sync A9).
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ValidationError

from shasmi.adapters.db import admin_repo, authz_repo
from shasmi.api.types import StrictModel
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules.admin import schemas as w
from shasmi.platform.authz.admin import SOD_PAIRS, check_grantable, check_sod, scope_resource
from shasmi.platform.authz.catalogue import APPROVAL_KEYS, PERMISSIONS
from shasmi.platform.authz.decide import Decision
from shasmi.platform.authz.grants import Grant, Resource, ScopeKind, effective_keys
from shasmi.platform.authz.mfa import check_factors
from shasmi.platform.authz.policies import evaluate
from shasmi.platform.authz.tiers import (
    SUPPORT_ONLY_KEYS,
    TIER_KEYS,
    can_manage_tier,
    grants_anything,
    tier_audience,
)
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = [
    "APPROVAL_KEYS",
    "TIER_ONLY_KEYS",
    "ProjectGrant",
    "SupportCommand",
    "admin_scope",
    "register",
    "self_block",
]

TIER_ONLY_KEYS = frozenset().union(*TIER_KEYS.values(), SUPPORT_ONLY_KEYS) - {"org.audit.read"}
_BLOCKING = frozenset({"DENY_SIGNIN", "DENY_ACCESS", "READ_ONLY"})


def _no(title: str, detail: str | None = None) -> ShasmiError:
    return ShasmiError(ProblemType.AUTHZ_DENIED, title, detail)


def _bad(title: str, detail: str | None = None) -> ShasmiError:
    return ShasmiError(ProblemType.VALIDATION, title, detail)


def _busy(title: str, detail: str | None = None) -> ShasmiError:
    return ShasmiError(ProblemType.CONFLICT_LOCKED, title, detail)


def _missing() -> ShasmiError:
    return ShasmiError(ProblemType.NOT_FOUND, "Not found")


def _online(uow: UnitOfWork) -> None:
    if uow.caller.offline:
        raise _bad("Admin changes need a live connection")


def _done(
    model: type[BaseModel], row: Mapping[str, Any] | None, status: int, kind: str, sid: UUID
) -> CommandResult:
    if row is None:
        raise _missing()
    return CommandResult(_kit.dump(model, row), status, kind, sid)


# ---- members --------------------------------------------------------------------------------------
def _member(uow: UnitOfWork, user: UUID, *, active: bool = False) -> dict[str, Any]:
    m = admin_repo.member_get(uow.session, uow.caller.org_id, user)
    if m is None:
        raise _missing()
    if not can_manage_tier(uow.tier, m["tier"]):
        raise _no("Only an Owner can change an Owner")
    if active and m["status"] != "ACTIVE":
        raise _bad("This person isn't an active member")
    return m


def _member_body(uow: UnitOfWork, user: UUID) -> dict[str, Any]:
    m = admin_repo.member_get(uow.session, uow.caller.org_id, user)
    return _kit.dump(w.Member, m) if m else {}


def _set_member(uow: UnitOfWork, cmd: Command, tier: str | None, status: str) -> CommandResult:
    _online(uow)
    user = _kit.uuid_of(cmd, "user_id")
    m = _member(uow, user)
    new_tier = tier or m["tier"]
    if tier_audience(new_tier) != tier_audience(m["tier"]) and m["live_grants"]:
        raise _busy("Take back this person's roles first", "internal and external roles don't mix")
    admin_repo.membership_change(uow.session, uow.caller.org_id, user, new_tier, status)
    return CommandResult(
        {"member": _member_body(uow, user)}, 200, "member", user, {"tier": new_tier, "status": status}
    )


def _tier(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(w.MemberTier, cmd)
    return _set_member(uow, cmd, p.tier, "ACTIVE")


def _suspend(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _set_member(uow, cmd, None, "SUSPENDED")


def _reactivate(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _set_member(uow, cmd, None, "ACTIVE")


def _remove(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    out = _set_member(uow, cmd, None, "SUSPENDED")
    user = _kit.uuid_of(cmd, "user_id")
    admin_repo.revoke_all_for(uow.session, uow.caller.org_id, user, uow.caller.user_id, uow.now())
    return CommandResult({"member": _member_body(uow, user)}, 200, "member", user, dict(out.audit_detail))


def _invite(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.InvitationCreate, cmd)
    token = secrets.token_urlsafe(32)
    iid, now = new_id(), uow.now()
    row = {
        "id": iid,
        "org": uow.caller.org_id,
        "email": p.email,
        "tier": p.tier,
        "hash": hashlib.sha256(token.encode()).digest(),
        "by": uow.caller.user_id,
        "expires": now + timedelta(days=p.expires_in_days),
    }
    admin_repo.invitation_insert(uow.session, row)
    inv = {
        "id": iid,
        "email": p.email,
        "tier": p.tier,
        "invited_by": uow.caller.user_id,
        "expires_at": row["expires"],
    }
    body = {"invitation": _kit.dump(w.Invitation, inv), "token": token}
    return CommandResult(body, 201, "invitation", iid, {"tier": p.tier})  # the token never reaches the audit


def _uninvite(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    iid = _kit.uuid_of(cmd, "invitation_id")
    if not admin_repo.invitation_revoke(uow.session, uow.caller.org_id, iid, uow.now()):
        raise _missing()
    return CommandResult({"withdrawn": True}, 200, "invitation", iid)


# ---- roles ----------------------------------------------------------------------------------------
def _check_keys(keys: Iterable[str], audience: str) -> list[str]:
    out = sorted(set(keys))
    unknown = [k for k in out if k not in PERMISSIONS]
    if unknown:
        raise _bad("Unknown permission", ", ".join(unknown))
    tiered = [k for k in out if k in TIER_ONLY_KEYS]
    if tiered:
        raise _bad(
            "These come with the Owner or Admin tier (or Shasmi support), not a role", ", ".join(tiered)
        )
    if audience == "EXTERNAL":
        inner = [k for k in out if not PERMISSIONS[k].external_ok]
        if inner:
            raise _bad("An external role can't hold internal permissions", ", ".join(inner))
    for a, b in SOD_PAIRS:
        if a in out and b in out:
            raise _no("Separation of duties", f"one role can't hold {a} and {b}")
    return out


def _escalation(uow: UnitOfWork, role: Mapping[str, Any], keys: list[str]) -> None:
    """Adding CRITICAL keys to a role people already hold gives those keys to them: the editor must hold
    them org-wide, as for a grant (RT-04)."""
    if not role.get("live_grants"):
        return
    added = set(keys) - set(role.get("permissions") or ())
    crit = sorted(k for k in added if PERMISSIONS[k].tier == "CRITICAL")
    held = effective_keys(uow.principal().grants, Resource(uow.caller.org_id))
    lacking = [k for k in crit if k not in held]
    if lacking:
        raise _no("You can only add approval keys you hold to a role people already have", ", ".join(lacking))


def _role(uow: UnitOfWork, cmd: Command, *, edit: bool) -> dict[str, Any]:
    role = admin_repo.role_get(uow.session, uow.caller.org_id, _kit.uuid_of(cmd, "role_id"), lock=True)
    if role is None:
        raise _missing()
    if edit and role["is_system"]:
        raise _busy("Built-in roles are read-only", "clone it to make your own version")
    return role


def _role_body(uow: UnitOfWork, rid: UUID, status: int) -> CommandResult:
    return _done(w.Role, admin_repo.role_get(uow.session, uow.caller.org_id, rid), status, "role", rid)


def _new_role(uow: UnitOfWork, key: str, name: str, audience: str, keys: list[str]) -> CommandResult:
    rid = new_id()
    row = {"id": rid, "org": uow.caller.org_id, "key": key, "name": name, "audience": audience}
    if not admin_repo.role_insert(uow.session, row):
        raise _busy("This role key is already used", key)
    admin_repo.role_set_permissions(uow.session, uow.caller.org_id, rid, keys)
    return _role_body(uow, rid, 201)


def _role_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.RoleCreate, cmd)
    return _new_role(uow, p.key, p.name, p.audience, _check_keys(p.permissions, p.audience))


def _role_clone(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.RoleClone, cmd)
    src = _role(uow, cmd, edit=False)
    keys = [k for k in src["permissions"] if k in PERMISSIONS and k not in TIER_ONLY_KEYS]
    return _new_role(uow, p.key, p.name, src["audience"], _check_keys(keys, src["audience"]))


def _role_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.RolePatch, cmd)
    role = _role(uow, cmd, edit=True)
    expect_version(int(role["version"]), cmd.expected_version)
    org = uow.caller.org_id
    admin_repo.role_update(uow.session, org, role["id"], p.name or role["name"])
    if "permissions" in p.model_fields_set:
        keys = _check_keys(p.permissions, role["audience"])
        _escalation(uow, role, keys)
        admin_repo.role_set_permissions(uow.session, org, role["id"], keys)
    return _role_body(uow, role["id"], 200)


def _role_delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    role = _role(uow, cmd, edit=True)
    expect_version(int(role["version"]), cmd.expected_version)
    admin_repo.role_delete(uow.session, uow.caller.org_id, role["id"])
    return CommandResult({"deleted": True}, 200, "role", role["id"], {"key": role["key"]})


# ---- branches and project moves -------------------------------------------------------------------
def _unit(uow: UnitOfWork, uid: UUID, *, lock: bool = False) -> dict[str, Any]:
    u = admin_repo.unit_get(uow.session, uow.caller.org_id, uid, lock=lock)
    if u is None:
        raise _missing()
    return u


def _unit_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.UnitCreate, cmd)
    path = p.key if p.parent_id is None else f"{_unit(uow, p.parent_id)['path']}.{p.key}"
    if path.count(".") >= 9:
        raise _bad("Branches go at most 10 levels deep")
    uid = new_id()
    if not admin_repo.unit_insert(
        uow.session, {"id": uid, "org": uow.caller.org_id, "path": path, "name": p.name}
    ):
        raise _busy("A branch with this key already exists here", path)
    return _done(w.Unit, admin_repo.unit_get(uow.session, uow.caller.org_id, uid), 201, "unit", uid)


def _unit_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.UnitPatch, cmd)
    u = _unit(uow, _kit.uuid_of(cmd, "unit_id"), lock=True)
    expect_version(int(u["version"]), cmd.expected_version)
    admin_repo.unit_update(uow.session, uow.caller.org_id, u["id"], p.name)
    return _done(w.Unit, admin_repo.unit_get(uow.session, uow.caller.org_id, u["id"]), 200, "unit", u["id"])


def _unit_delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    u = _unit(uow, _kit.uuid_of(cmd, "unit_id"), lock=True)
    expect_version(int(u["version"]), cmd.expected_version)
    use = admin_repo.unit_use(uow.session, uow.caller.org_id, u["id"])
    if any(use.values()):
        detail = f"{use['children']} sub-branches, {use['projects']} projects, {use['grants']} live grants"
        raise _busy("Empty the branch first", detail)
    admin_repo.unit_tombstone(uow.session, uow.caller.org_id, u["id"], uow.now())
    return CommandResult({"deleted": True}, 200, "unit", u["id"], {"path": u["path"]})


def _move(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.ProjectMove, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    target = Resource(uow.caller.org_id)
    if p.unit_id is not None:
        target = Resource(uow.caller.org_id, unit_path=_unit(uow, p.unit_id)["path"])
    uow.require("project.create", target)  # you may put projects there (design section 2)
    admin_repo.project_move(uow.session, uow.caller.org_id, project["id"], p.unit_id)
    rows = admin_repo.project_list(uow.session, uow.caller.org_id, pid=project["id"])
    detail = {"from_unit": str(project.get("unit_id")), "to_unit": str(p.unit_id), "reason": p.reason}
    return CommandResult(
        {"project": _kit.dump(w.ProjectRef, rows[0]) if rows else {}}, 200, "project", project["id"], detail
    )


# ---- grants and delegations -----------------------------------------------------------------------
def admin_scope(uow: UnitOfWork, kind: str, sid: UUID | None) -> tuple[UUID, str | None]:
    """Resolve an admin-screen scope to (scope id, unit path); 404 when the unit or project isn't there."""
    org = uow.caller.org_id
    if kind == "ORG":
        return org, None
    if sid is None:
        raise _bad("scope_id is required")
    if kind == "UNIT":
        return sid, _unit(uow, sid)["path"]
    return sid, uow.project(sid).unit_path


def _grant(uow: UnitOfWork, kind: str, sid: UUID | None, keys: Iterable[str], **kw: Any) -> Grant:
    scope_id, path = admin_scope(uow, kind, sid)
    project = scope_id if kind == "PROJECT" else None
    return Grant(
        uow.caller.org_id,
        cast(ScopeKind, kind),
        scope_id,
        frozenset(keys),
        unit_path=path,
        scope_project_id=project,
        **kw,
    )


class ProjectGrant(StrictModel):
    """A role on the project in the path (project administrators)."""

    user_id: UUID
    role_id: UUID
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    reason: w.ReasonText


def _give(uow: UnitOfWork, p: Any, kind: str, scope: UUID | None, *, admin: bool) -> CommandResult:
    """Give a role on a scope. Grant hierarchy (Sebin, Dec 25): an Owner gives any role, an Admin any
    role without approval keys they lack, a project administrator only keys they hold there. SoD,
    audience and expiry rules apply to everyone; no self-grants (database)."""
    _online(uow)
    s, org = uow.session, uow.caller.org_id
    m = _member(uow, p.user_id, active=True)
    role = admin_repo.role_get(s, org, p.role_id)
    if role is None:
        raise _missing()
    if role["audience"] != tier_audience(m["tier"]):
        raise _bad("External roles go to external members, and internal roles to internal members")
    if role["audience"] == "EXTERNAL" and p.valid_until is None:
        raise _bad("External grants need an end date within 90 days")
    if p.valid_from and p.valid_until and p.valid_until <= p.valid_from:
        raise _bad("valid_until must be after valid_from")
    new = _grant(uow, kind, scope, role["permissions"], role_id=role["id"], audience=role["audience"])
    check_sod(authz_repo.load_grants(s, org, p.user_id, uow.now()), new)
    check_grantable(
        uow.principal().grants, new, manages_members=admin, top=admin and grants_anything(uow.tier)
    )
    aid = new_id()
    row = {
        "id": aid, "org": org, "user": p.user_id, "role": role["id"], "kind": kind, "scope": new.scope_id,
        "valid_from": p.valid_from or uow.now(), "valid_until": p.valid_until, "by": uow.caller.user_id,
        "reason": p.reason,
    }  # fmt: skip
    admin_repo.assignment_insert(s, row)
    return _done(w.Assignment, admin_repo.assignment_get(s, org, aid), 201, "role_assignment", aid)


def grantable_roles(uow: UnitOfWork, project: Resource) -> list[dict[str, Any]]:
    """Roles the caller may give on this project through the project route (keys they hold there)."""
    out = []
    for role in admin_repo.role_list(uow.session, uow.caller.org_id, limit=500):
        new = Grant(
            uow.caller.org_id,
            "PROJECT",
            cast(UUID, project.project_id),
            frozenset(role["permissions"]),
            unit_path=project.unit_path,
            scope_project_id=project.project_id,
        )
        try:
            check_grantable(uow.principal().grants, new)
        except ShasmiError:
            continue
        out.append(role)
    return out


def _assign(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(w.AssignmentCreate, cmd)
    return _give(uow, p, p.scope_kind, p.scope_id, admin=True)


def _project_assign(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _give(uow, _kit.parse(ProjectGrant, cmd), "PROJECT", cmd.project_id, admin=False)


def _take_back(uow: UnitOfWork, cmd: Command, project: UUID | None) -> CommandResult:
    _online(uow)
    s, org = uow.session, uow.caller.org_id
    aid = _kit.uuid_of(cmd, "assignment_id")
    a = admin_repo.assignment_get(s, org, aid)
    if a is None or (project is not None and (a["scope_kind"], a["scope_id"]) != ("PROJECT", project)):
        raise _missing()
    _member(uow, a["user_id"])
    if not admin_repo.assignment_revoke(s, org, aid, uow.caller.user_id, uow.now()):
        raise _busy("This grant was already taken back")
    return _done(w.Assignment, admin_repo.assignment_get(s, org, aid), 200, "role_assignment", aid)


def _unassign(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _take_back(uow, cmd, None)


def _project_unassign(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _take_back(uow, cmd, cmd.project_id)


def _delegate(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.DelegationCreate, cmd)
    s, org, now = uow.session, uow.caller.org_id, uow.now()
    if p.from_user_id == p.to_user_id:
        raise _bad("Someone can't delegate to themselves")
    _member(uow, p.from_user_id, active=True)
    to = _member(uow, p.to_user_id, active=True)
    if not now < p.valid_until <= now + timedelta(days=30):
        raise _bad("A delegation ends within 30 days")
    keys = _check_keys(p.permission_keys, tier_audience(to["tier"]))
    lent = _grant(uow, p.scope_kind, p.scope_id, keys)
    own = [g for g in authz_repo.load_grants(s, org, p.from_user_id, uow.now()) if g.role_id is not None]
    lacking = sorted(set(keys) - effective_keys(own, scope_resource(lent)))
    if lacking:
        raise _bad("The person delegating doesn't hold these here", ", ".join(lacking))
    check_sod(authz_repo.load_grants(s, org, p.to_user_id, uow.now()), lent)
    did = new_id()
    row = {
        "id": did, "org": org, "from_user": p.from_user_id, "to_user": p.to_user_id, "kind": p.scope_kind,
        "scope": lent.scope_id, "keys": keys, "valid_until": p.valid_until, "reason": p.reason,
    }  # fmt: skip
    admin_repo.delegation_insert(s, row)
    return _done(w.Delegation, admin_repo.delegation_get(s, org, did), 201, "delegation", did)


def _undelegate(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    s, org = uow.session, uow.caller.org_id
    did = _kit.uuid_of(cmd, "delegation_id")
    if not admin_repo.delegation_revoke(s, org, did, uow.now()):
        raise _missing()
    return _done(w.Delegation, admin_repo.delegation_get(s, org, did), 200, "delegation", did)


# ---- access rules ---------------------------------------------------------------------------------
_POLICY_FIELDS = tuple(f for f in w.PolicyCreate.model_fields if f != "allow_self_block")


def self_block(uow: UnitOfWork, row: Mapping[str, Any]) -> str | None:
    """Why this rule would block the caller as they are right now (deny or read-only), or None."""
    policy = authz_repo.policy_from_row(dict(row) | {"id": row.get("id") or new_id()})
    p = uow.principal()
    out = evaluate((policy,), p.role_ids, p.context)
    return out.reason if out.effect in _BLOCKING else None


def _policy_row(uow: UnitOfWork, values: Mapping[str, Any], allow_self_block: bool) -> dict[str, Any]:
    v = {k: values.get(k) for k in _POLICY_FIELDS}
    try:  # the merged rule still needs a condition and a whole time window
        w.PolicyCreate.model_validate(v)
    except ValidationError:
        raise _bad("A rule needs at least one condition, and both ends of a time window") from None
    if (
        v["applies_role_id"]
        and admin_repo.role_get(uow.session, uow.caller.org_id, v["applies_role_id"]) is None
    ):
        raise _missing()
    if not allow_self_block and (why := self_block(uow, v)):
        raise _busy("This rule would block you right now", why)
    return v | {
        "allowed_cidrs": list(v["allowed_cidrs"] or []),
        "allowed_days": list(v["allowed_days"] or []),
    }


def _policy_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.PolicyCreate, cmd)
    v = _policy_row(uow, p.model_dump(), p.allow_self_block)
    pid, org = new_id(), uow.caller.org_id
    row = v | {"id": pid, "org": org, "created_by": uow.caller.user_id, "created_at": uow.now()}
    admin_repo.policy_insert(uow.session, row)
    return _done(w.Policy, admin_repo.policy_get(uow.session, org, pid), 201, "access_policy", pid)


def _policy(uow: UnitOfWork, cmd: Command) -> dict[str, Any]:
    row = admin_repo.policy_get(uow.session, uow.caller.org_id, _kit.uuid_of(cmd, "policy_id"), lock=True)
    if row is None:
        raise _missing()
    expect_version(int(row["version"]), cmd.expected_version)
    return row


def _policy_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.PolicyPatch, cmd)
    row = _policy(uow, cmd)
    changed = p.model_dump(exclude_unset=True)
    flag = bool(changed.pop("allow_self_block", False))
    v = _policy_row(uow, row | changed, flag)
    admin_repo.policy_update(uow.session, v | {"id": row["id"], "org": uow.caller.org_id})
    return _done(
        w.Policy,
        admin_repo.policy_get(uow.session, uow.caller.org_id, row["id"]),
        200,
        "access_policy",
        row["id"],
    )


def _policy_delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    row = _policy(uow, cmd)
    admin_repo.policy_tombstone(uow.session, uow.caller.org_id, row["id"], uow.now())
    return CommandResult({"deleted": True}, 200, "access_policy", row["id"], {"name": row["name"]})


# ---- devices, support, limits, settings -----------------------------------------------------------
def _device(uow: UnitOfWork, cmd: Command, action: Literal["approve", "revoke"]) -> CommandResult:
    _online(uow)
    s, org = uow.session, uow.caller.org_id
    dev = admin_repo.device_get(s, org, _kit.uuid_of(cmd, "device_id"), lock=True)
    if dev is None:
        raise _missing()
    if dev["revoked_at"] is not None:
        raise _busy("This device was revoked", "the person sets it up again to get a new one")
    if action == "approve":
        if dev["approved_at"] is not None:
            raise _busy("This device is already approved")
        admin_repo.device_set(s, org, dev["id"], approve_by=uow.caller.user_id, at=uow.now())
    else:
        _member(uow, dev["user_id"])
        admin_repo.device_set(s, org, dev["id"], approve_by=None, at=uow.now())
    return _done(w.Device, admin_repo.device_get(s, org, dev["id"]), 200, "device", dev["id"])


def _device_approve(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _device(uow, cmd, "approve")


def _device_revoke(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _device(uow, cmd, "revoke")


class SupportCommand(w.SupportGrantCreate):
    """What the route sends: the request plus the support account the support desk named."""

    support_user_id: UUID


def _support(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(SupportCommand, cmd)
    gid, org = new_id(), uow.caller.org_id
    row = {
        "id": gid, "org": org, "by": uow.caller.user_id, "support_user": p.support_user_id, "scope": p.scope,
        "reason": p.reason, "expires": uow.now() + timedelta(hours=p.hours),
    }  # fmt: skip
    admin_repo.support_insert(uow.session, row)
    detail = {"scope": p.scope, "hours": p.hours}
    return CommandResult(
        _kit.dump(w.SupportGrant, admin_repo.support_get(uow.session, org, gid) or {}),
        201,
        "support_grant",
        gid,
        detail,
    )


def _unsupport(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    gid, org = _kit.uuid_of(cmd, "grant_id"), uow.caller.org_id
    if not admin_repo.support_revoke(uow.session, org, gid, uow.now()):
        raise _missing()
    return _done(w.SupportGrant, admin_repo.support_get(uow.session, org, gid), 200, "support_grant", gid)


def _limit_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.LimitCreate, cmd)
    s, org = uow.session, uow.caller.org_id
    if p.permission_key not in APPROVAL_KEYS:
        raise _bad("Limits apply to approval keys", ", ".join(sorted(APPROVAL_KEYS)))
    if admin_repo.role_get(s, org, p.role_id) is None:
        raise _missing()
    lid = new_id()
    row = {
        "id": lid,
        "org": org,
        "role": p.role_id,
        "key": p.permission_key,
        "amount": p.max_amount,
        "currency": p.currency,
    }
    if not admin_repo.limit_insert(s, row):
        raise _busy("This role already has a limit for this key", "change that one")
    return _done(w.Limit, admin_repo.limit_get(s, org, lid), 201, "approval_limit", lid)


def _limit_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.LimitPatch, cmd)
    s, org = uow.session, uow.caller.org_id
    row = admin_repo.limit_get(s, org, _kit.uuid_of(cmd, "limit_id"), lock=True)
    if row is None:
        raise _missing()
    expect_version(int(row["version"]), cmd.expected_version)
    admin_repo.limit_update(s, org, row["id"], p.max_amount, p.currency or row["currency"])
    return _done(w.Limit, admin_repo.limit_get(s, org, row["id"]), 200, "approval_limit", row["id"])


def _settings(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.SettingsPatch, cmd)
    s, org = uow.session, uow.caller.org_id
    row = admin_repo.settings_get(s, org, lock=True)
    if row is None:
        raise _missing()
    expect_version(int(row["version"]), cmd.expected_version)
    changed = p.model_dump(exclude_unset=True)
    if any(v is None for v in changed.values()):
        raise _bad("Settings can't be cleared")
    if "mfa_factors" in changed:
        check_factors(changed["mfa_factors"])
    hours = changed.get("working_day_hours")
    if hours is not None and not (0 < hours <= 24 and hours == round(hours, 2)):
        raise _bad("A working day is above 0 and at most 24 hours, to two decimals")
    admin_repo.settings_update(s, org, {k: v for k, v in (row | changed).items() if k != "version"})
    return CommandResult(
        _kit.dump(w.Settings, admin_repo.settings_get(s, org) or {}), 200, "org_settings", org, changed
    )


_COMMANDS: tuple[tuple[str, str, Any], ...] = (
    ("admin.member.tier", "org.members.manage", _tier),
    ("admin.member.suspend", "org.members.manage", _suspend),
    ("admin.member.reactivate", "org.members.manage", _reactivate),
    ("admin.member.remove", "org.members.manage", _remove),
    ("admin.invitation.create", "org.members.manage", _invite),
    ("admin.invitation.revoke", "org.members.manage", _uninvite),
    ("admin.role.create", "org.roles.manage", _role_create),
    ("admin.role.clone", "org.roles.manage", _role_clone),
    ("admin.role.update", "org.roles.manage", _role_update),
    ("admin.role.delete", "org.roles.manage", _role_delete),
    ("admin.unit.create", "org.units.manage", _unit_create),
    ("admin.unit.update", "org.units.manage", _unit_update),
    ("admin.unit.delete", "org.units.manage", _unit_delete),
    ("admin.project.move", "project.move", _move),
    ("admin.assignment.create", "org.members.manage", _assign),
    ("admin.assignment.revoke", "org.members.manage", _unassign),
    ("project.member.grant", "project.members.manage", _project_assign),
    ("project.member.revoke", "project.members.manage", _project_unassign),
    ("admin.delegation.create", "org.members.manage", _delegate),
    ("admin.delegation.revoke", "org.members.manage", _undelegate),
    ("admin.policy.create", "org.policies.manage", _policy_create),
    ("admin.policy.update", "org.policies.manage", _policy_update),
    ("admin.policy.delete", "org.policies.manage", _policy_delete),
    ("admin.device.approve", "org.policies.manage", _device_approve),
    ("admin.device.revoke", "org.policies.manage", _device_revoke),
    ("admin.support.grant", "support.grant", _support),
    ("admin.support.revoke", "support.grant", _unsupport),
    ("admin.limit.create", "org.roles.manage", _limit_create),
    ("admin.limit.update", "org.roles.manage", _limit_update),
    ("admin.settings.update", "org.policies.manage", _settings),
)


def register(bus: CommandBus, table: Iterable[tuple[str, str, Any]] = _COMMANDS) -> None:
    """Register admin commands, by default every one here (ORG-scoped keys check the org; project.move
    checks the project). modules.registry also passes the MFA table (modules.admin.mfa.COMMANDS)."""
    for type_, key, handler in table:
        bus.register(type_, 1, permission=key, handler=handler)
