"""Read models for the admin area: your own capabilities, the access review ("who can do what where"),
policy previews and plan features. Pure reads in the caller's unit of work; nothing here decides access
on its own: it reports what decide() and the grants already say."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from ipaddress import ip_address
from typing import Any
from uuid import UUID

from shasmi.adapters.db import admin_repo, authz_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz.catalogue import PERMISSIONS
from shasmi.platform.authz.grants import Grant, Resource
from shasmi.platform.authz.policies import Outcome, evaluate
from shasmi.platform.authz.tiers import TIER_KEYS, tier_audience
from shasmi.platform.uow import UnitOfWork

__all__ = ["PLAN_FEATURES", "access_review", "capabilities", "preview"]

# Seam: what each hosting tier includes (orgs.tier, migration 0010). Plan names and prices are Sebin's to set;
# nothing is enforced from this table yet.
PLAN_FEATURES: dict[str, dict[str, bool]] = {
    "SHARED": {"own_subdomain": False, "dedicated_database": False, "sso": False, "custom_roles": True,
               "access_rules": True, "support_access": True},
    "SUBDOMAIN": {"own_subdomain": True, "dedicated_database": False, "sso": True, "custom_roles": True,
                  "access_rules": True, "support_access": True},
    "DEDICATED": {"own_subdomain": True, "dedicated_database": True, "sso": True, "custom_roles": True,
                  "access_rules": True, "support_access": True},
}  # fmt: skip
SOON = timedelta(days=14)


def capabilities(uow: UnitOfWork, resource: Resource) -> dict[str, Any]:
    """Your effective keys on the org or one project, keys waiting for MFA, and keys a rule took away."""
    scoped = resource.project_id is not None
    allowed, step_up, blocked = [], [], {}
    for key, perm in sorted(PERMISSIONS.items()):
        if perm.scope == "PROJECT" and not scoped:
            continue
        d = uow.decide(key, resource)
        if d.allowed:
            allowed.append(key)
        elif d.step_up:
            step_up.append(key)
        elif d.policy_id is not None:
            blocked[key] = d.reason
    return {"allowed": allowed, "step_up": step_up, "blocked": blocked, "tier": uow.tier}


def preview(uow: UnitOfWork, q: Any) -> Outcome:
    """What the access rules would do to a made-up request (unset fields take the caller's own values)."""
    p = uow.principal()
    ctx = p.context
    role_ids, audience = p.role_ids, ctx.audience
    if q.user_id is not None:
        m = admin_repo.member_get(uow.session, uow.caller.org_id, q.user_id)
        if m is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        grants = authz_repo.load_grants(uow.session, uow.caller.org_id, q.user_id, uow.now())
        role_ids = frozenset(g.role_id for g in grants if g.role_id is not None)
        audience = tier_audience(m["tier"])
    try:
        ip = ip_address(q.client_ip) if q.client_ip else ctx.client_ip
    except ValueError:
        raise ShasmiError(ProblemType.VALIDATION, "Not an IP address") from None
    at: datetime = q.at.astimezone(ctx.local_time.tzinfo) if q.at else ctx.local_time
    ctx = replace(
        ctx,
        client_ip=ip,
        local_time=at,
        aal=q.aal or ctx.aal,
        device_registered=ctx.device_registered if q.device_registered is None else q.device_registered,
        offline=ctx.offline if q.offline is None else q.offline,
        audience=audience,
        signing_in=q.signing_in,
    )
    return evaluate(authz_repo.load_policies(uow.session, uow.caller.org_id), role_ids, ctx)


def _labels(uow: UnitOfWork) -> dict[UUID, str]:
    s, org = uow.session, uow.caller.org_id
    labels: dict[UUID, str] = {u["id"]: u["name"] for u in admin_repo.unit_list(s, org)}
    for p in admin_repo.project_directory(s) or admin_repo.project_list(s, org, limit=10_000):
        labels[p["id"]] = f"{p['code']} {p['name']}"
    o = admin_repo.org_get(s, org)
    labels[org] = o["name"] if o else "Company"
    return labels


def _row(g: Grant, uid: UUID, source: str, name: str, ctx: dict[str, Any]) -> dict[str, Any]:
    until = ctx.get("valid_until")
    return {
        "user_id": uid,
        "user_name": ctx["names"].get(uid),
        "source": source,
        "name": name,
        "scope_kind": g.scope_kind,
        "scope_id": g.scope_id,
        "scope_label": ctx["labels"].get(g.scope_id),
        "permissions": sorted(g.permissions),
        "external": bool(ctx.get("external")),
        "valid_until": until,
        "expires_soon": until is not None and until - ctx["now"] < SOON,
    }


def access_review(
    uow: UnitOfWork, *, user: UUID | None, key: str | None, project: Resource | None
) -> list[dict[str, Any]]:
    """Every live source of rights in the org, external and soonest-ending first."""
    s, org, now = uow.session, uow.caller.org_id, uow.now()
    names = {
        m["user_id"]: m["name"]
        for m in admin_repo.member_list(s, org, {"status": "ACTIVE", "limit": 100_000})
    }
    tiers = admin_repo.member_tiers(s, org)
    labels = _labels(uow)
    paths = {u["id"]: u["path"] for u in admin_repo.unit_list(s, org)}
    base: dict[str, Any] = {"names": names, "labels": labels, "now": now}
    rows: list[tuple[Grant, dict[str, Any]]] = []
    for a in admin_repo.live_assignments(s, org):
        keys = frozenset(a["permissions"])
        g = Grant(
            org,
            a["scope_kind"],
            a["scope_id"],
            keys,
            role_id=a["role_id"],
            unit_path=paths.get(a["scope_id"]),
        )
        extra = {"external": a["audience"] == "EXTERNAL", "valid_until": a["valid_until"]}
        rows.append((g, _row(g, a["user_id"], "ROLE", a["role_name"], base | extra)))
    for d in admin_repo.live_delegations(s, org):
        keys = frozenset(d["permission_keys"])
        g = Grant(org, d["scope_kind"], d["scope_id"], keys, unit_path=paths.get(d["scope_id"]))
        name = f"From {d['from_name'] or 'someone'}"
        rows.append(
            (g, _row(g, d["to_user_id"], "DELEGATION", name, base | {"valid_until": d["valid_until"]}))
        )
    for uid, tier in tiers.items():
        if tier_keys := TIER_KEYS.get(tier):
            g = Grant(org, "ORG", org, tier_keys)
            rows.append((g, _row(g, uid, "TIER", tier.title(), base)))
    out = []
    for g, r in rows:
        if user is not None and r["user_id"] != user:
            continue
        if key is not None and key not in g.permissions:
            continue
        if project is not None and not g.covers(project):
            continue
        out.append(r)
    out.sort(
        key=lambda r: (
            not r["external"],
            r["valid_until"] is None,
            r["valid_until"] or now,
            r["user_name"] or "",
        )
    )
    return out
