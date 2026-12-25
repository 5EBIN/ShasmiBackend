"""Migration 0010 on real Postgres: my_orgs() returns only the caller's own active memberships, the app
role still can't read other orgs' memberships, single-membership orgs hold, subdomain tiers need a slug."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from .conftest import World


def _org(world: World, name: str, **cols: object) -> uuid.UUID:
    oid = uuid.uuid4()
    world.sql("INSERT INTO orgs (id, name) VALUES (:i, :n)", i=oid, n=name)
    world.sql("INSERT INTO org_settings (org_id) VALUES (:i)", i=oid)
    if cols:  # test-only column names, set together so the tier/slug check sees both
        sets = ", ".join(f"{col} = :{col}" for col in cols)
        world.sql(f"UPDATE orgs SET {sets} WHERE id = :i", i=oid, **cols)
    return oid


def _join(world: World, org: uuid.UUID, user: str, status: str = "ACTIVE") -> None:
    world.sql(
        "INSERT INTO org_memberships (org_id, user_id, org_role, status) VALUES (:o, :u, 'MEMBER', :s)",
        o=org, u=world.users[user], s=status,
    )  # fmt: skip


def _mine(app_engine: Engine, user: uuid.UUID | None) -> set[uuid.UUID]:
    with app_engine.begin() as c:
        c.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": str(user) if user else ""})
        return {r.org_id for r in c.execute(text("SELECT org_id FROM shasmi_priv.my_orgs()"))}


def test_my_orgs_returns_only_own_active_memberships(world: World, app_engine: Engine) -> None:
    world.user("a")
    world.user("b")
    world.user("c", status="INVITED")
    other = _org(world, "Other Co")
    _join(world, other, "a")
    assert _mine(app_engine, world.users["a"]) == {world.org, other}
    assert _mine(app_engine, world.users["b"]) == {world.org}
    assert _mine(app_engine, world.users["c"]) == set()
    assert _mine(app_engine, None) == set()
    with app_engine.begin() as c:  # the app role itself still sees no membership without an org bound
        c.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": str(world.users["a"])})
        assert c.execute(text("SELECT count(*) FROM shasmi.org_memberships")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM shasmi.orgs")).scalar() == 0


def test_single_membership_orgs(world: World) -> None:
    world.user("a")
    solo = _org(world, "Solo Co", single_membership=True)
    with pytest.raises(DBAPIError, match="only one organisation"):
        _join(world, solo, "a")  # a is already in world.org
    _join(world, solo, "a", status="SUSPENDED")  # a suspended membership doesn't count
    world.user("b")
    shared = _org(world, "Shared Co")
    _join(world, shared, "b")
    with pytest.raises(DBAPIError, match="also belong to another"):
        world.sql("UPDATE orgs SET single_membership = true WHERE id = :i", i=shared)


def test_subdomain_tier_needs_a_valid_slug(world: World) -> None:
    with pytest.raises(DBAPIError):
        _org(world, "No Slug", tier="SUBDOMAIN")
    with pytest.raises(DBAPIError):
        _org(world, "Bad Slug", slug="www")
    assert _org(world, "Acme", tier="SUBDOMAIN", slug=f"acme{uuid.uuid4().hex[:8]}")
