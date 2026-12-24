"""Unit of work on real Postgres: membership first, RLS underneath, grants loaded per request."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import pytest
from sqlalchemy import Engine, text

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz.grants import Resource
from shasmi.platform.uow import Caller, Runtime, UnitOfWork, transaction

from .conftest import World, as_app, caller


def test_suspended_and_removed_members_get_403_and_no_rows(
    world: World, rt: Runtime, app_engine: Engine
) -> None:
    """AT-1: the API refuses, and the database returns nothing even with the org set directly."""
    world.user("sus", status="SUSPENDED")
    world.user("inv", status="INVITED")
    world.project("P1")
    for name in ("sus", "inv"):
        with pytest.raises(ShasmiError) as e:
            UnitOfWork(rt, caller(world, name)).__enter__()
        assert e.value.problem_type is ProblemType.AUTHZ_DENIED
        with app_engine.begin() as c:
            as_app(c, world.org, world.users[name])
            assert c.execute(text("SELECT count(*) FROM shasmi.projects")).scalar() == 0
            assert c.execute(text("SELECT count(*) FROM shasmi.audit_events")).scalar() == 0


def test_other_org_is_refused(world: World, rt: Runtime, admin_engine: Engine) -> None:
    world.user("amy")
    other = World(admin_engine)
    other.sql("INSERT INTO orgs (id, name, currency) VALUES (:o, 'other', 'AED')", o=other.org)
    other.project("X1")
    with pytest.raises(ShasmiError):
        UnitOfWork(rt, Caller(other.org, world.users["amy"])).__enter__()


def test_project_visibility_and_expiry(world: World, rt: Runtime) -> None:
    """RD-08 through the platform: a project grant sees its project only; an expired grant sees nothing."""
    world.user("est")
    world.user("old")
    world.role("PREP", "ipc.prepare")
    p1, p2 = world.project("G1"), world.project("G2")
    world.grant("est", "PREP", "PROJECT", p1)
    world.grant("old", "PREP", "PROJECT", p1, valid_until=datetime.now(UTC) - timedelta(minutes=1))
    with UnitOfWork(rt, caller(world, "est")) as uow:
        assert uow.require("ipc.prepare", uow.project(p1)).allowed
        with pytest.raises(ShasmiError) as e:
            uow.project(p2)
        assert e.value.problem_type is ProblemType.NOT_FOUND  # hidden, not "forbidden"
    with UnitOfWork(rt, caller(world, "old")) as uow, pytest.raises(ShasmiError):
        uow.project(p1)


def test_unit_grant_covers_sub_units_only(world: World, rt: Runtime) -> None:
    world.user("br")
    world.role("PREP", "ipc.prepare")
    uae, dxb, auh = world.unit("uae"), world.unit("uae.dxb"), world.unit("uae.auh")
    p_dxb, p_auh = world.project("D1", dxb), world.project("A1", auh)
    world.grant("br", "PREP", "UNIT", dxb)
    with UnitOfWork(rt, caller(world, "br")) as uow:
        assert uow.require("ipc.prepare", uow.project(p_dxb)).allowed
        with pytest.raises(ShasmiError):
            uow.project(p_auh)
    world.grant("br", "PREP", "UNIT", uae)
    with UnitOfWork(rt, caller(world, "br")) as uow:
        assert uow.require("ipc.prepare", uow.project(p_auh)).allowed


def test_revoke_applies_on_the_next_request(world: World, rt: Runtime) -> None:
    """RT-08: no roles in tokens; the authz epoch bump defeats the cache on the very next request."""
    world.user("qs")
    world.role("PREP", "ipc.prepare")
    p1 = world.project("R1")
    gid = world.grant("qs", "PREP", "ORG", world.org)
    with UnitOfWork(rt, caller(world, "qs")) as uow:
        assert uow.require("ipc.prepare", uow.project(p1)).allowed
    world.sql("UPDATE role_assignments SET revoked_at = now() WHERE id = :g", g=gid)
    with UnitOfWork(rt, caller(world, "qs")) as uow:
        with pytest.raises(ShasmiError):
            uow.require("ipc.prepare", Resource(world.org, p1))


def test_context_policy_from_the_database(world: World, rt: Runtime) -> None:
    world.user("cm")
    world.role("PREP", "ipc.prepare", "cost.net.read")
    p1 = world.project("C1")
    world.grant("cm", "PREP", "ORG", world.org)
    world.sql(
        "INSERT INTO access_policies (id, org_id, name, allowed_cidrs, effect, created_by) "
        "VALUES (gen_random_uuid(), :o, 'Office', ARRAY['10.0.0.0/8']::cidr[], 'READ_ONLY', :u)",
        o=world.org,
        u=world.users["cm"],
    )
    inside = caller(world, "cm", client_ip=ip_address("10.1.2.3"))
    outside = caller(world, "cm", client_ip=ip_address("198.51.100.7"))
    with UnitOfWork(rt, inside) as uow:
        assert uow.require("ipc.prepare", uow.project(p1)).allowed
    with UnitOfWork(rt, outside) as uow:
        r = uow.project(p1)
        assert uow.require("cost.net.read", r).allowed
        with pytest.raises(ShasmiError) as e:
            uow.require("ipc.prepare", r)
        assert "Office" in (e.value.detail or "")


def test_delegation_lends_only_what_the_giver_holds(world: World, rt: Runtime) -> None:
    world.user("boss")
    world.user("deputy")
    world.role("PREP", "ipc.prepare")
    p1 = world.project("L1")
    world.grant("boss", "PREP", "PROJECT", p1)  # 0004: the delegation alone makes the project visible
    world.sql(
        "INSERT INTO delegations (id, org_id, from_user_id, to_user_id, scope_kind, scope_id, "
        "permission_keys, "
        "valid_until, reason) VALUES (gen_random_uuid(), :o, :a, :b, 'PROJECT', :p, "
        "ARRAY['ipc.prepare','variation.approve'], now() + interval '1 day', 'leave')",
        o=world.org,
        a=world.users["boss"],
        b=world.users["deputy"],
        p=p1,
    )
    with UnitOfWork(rt, caller(world, "deputy")) as uow:
        r = uow.project(p1)
        assert uow.require("ipc.prepare", r).allowed
        with pytest.raises(ShasmiError):
            uow.require("variation.approve", r)


def test_lock_timeout_is_409_locked(world: World, rt: Runtime, admin_engine: Engine) -> None:
    world.user("a")
    world.role("PREP", "ipc.prepare")
    p1 = world.project("K1")
    world.grant("a", "PREP", "ORG", world.org)
    with admin_engine.connect() as holder:
        holder.execute(text("BEGIN"))
        holder.execute(text("SELECT 1 FROM shasmi.projects WHERE id = :p FOR UPDATE"), {"p": p1})

        def edit(uow: UnitOfWork) -> None:
            uow.session.execute(text("SET LOCAL lock_timeout = '100ms'"))
            uow.session.execute(text("SELECT 1 FROM shasmi.projects WHERE id = :p FOR UPDATE"), {"p": p1})

        with pytest.raises(ShasmiError) as e:
            transaction(rt, caller(world, "a"), edit)
        assert e.value.problem_type is ProblemType.CONFLICT_LOCKED
        holder.execute(text("ROLLBACK"))


def _delegate(world: World, giver: str, to: str, kind: str, scope: object, *keys: str) -> None:
    world.sql(
        "INSERT INTO delegations (id, org_id, from_user_id, to_user_id, scope_kind, scope_id, "
        "permission_keys, valid_until, reason) "
        "VALUES (gen_random_uuid(), :o, :a, :b, :k, :s, :keys, now() + interval '1 day', 'x')",
        o=world.org,
        a=world.users[giver],
        b=world.users[to],
        k=kind,
        s=scope,
        keys=list(keys),
    )


def test_unit_grant_holder_can_delegate_a_project_under_the_unit(world: World, rt: Runtime) -> None:
    """Scope-tree rule: a UNIT grant covers the projects below it, so its holder can lend a key on one
    of them; a project in a sibling unit gives nothing. (Python side; the deputy also has a view grant
    so this doesn't depend on the database's visibility function.)"""
    world.user("head")
    world.user("dep")
    world.role("PREP", "ipc.prepare")
    world.role("VIEW", "cost.net.read")
    dxb, auh = world.unit("uae.dxb"), world.unit("uae.auh")
    p_in, p_out = world.project("U1", dxb), world.project("U2", auh)
    world.grant("head", "PREP", "UNIT", dxb)
    world.grant("dep", "VIEW", "PROJECT", p_in)
    world.grant("dep", "VIEW", "PROJECT", p_out)
    _delegate(world, "head", "dep", "PROJECT", p_in, "ipc.prepare")
    _delegate(world, "head", "dep", "PROJECT", p_out, "ipc.prepare")
    with UnitOfWork(rt, caller(world, "dep")) as uow:
        assert uow.require("ipc.prepare", uow.project(p_in)).allowed
        with pytest.raises(ShasmiError):
            uow.require("ipc.prepare", uow.project(p_out))


@pytest.mark.xfail(
    strict=True,
    reason="needs the giver_holds() UNIT-over-project fix in the next migration "
    "(SQL in project files shasmi/t2/giver_holds_unit_fix.sql); remove this mark when it lands",
)
def test_unit_grant_delegation_makes_the_project_visible_in_the_database(world: World, rt: Runtime) -> None:
    """Database side of the same rule: shasmi.giver_holds() must see the UNIT grant over the project."""
    world.user("head")
    world.user("dep")
    world.role("PREP", "ipc.prepare")
    dxb = world.unit("uae.dxb")
    p_in = world.project("V1", dxb)
    world.grant("head", "PREP", "UNIT", dxb)
    _delegate(world, "head", "dep", "PROJECT", p_in, "ipc.prepare")
    with UnitOfWork(rt, caller(world, "dep")) as uow:
        assert uow.require("ipc.prepare", uow.project(p_in)).allowed
