"""Migration 0004 on real Postgres: epoch bump without a bound org, delegations in project
visibility (same rule as the Python loader), and job discovery for workers."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, text

from .conftest import World, as_app


def _epoch(world: World) -> int:
    with world.admin.connect() as c:
        return int(
            c.execute(
                text("SELECT authz_epoch FROM shasmi.orgs WHERE id = :o"), {"o": world.org}
            ).scalar_one()
        )


def test_grant_change_without_bound_org_bumps_epoch(world: World) -> None:
    world.user("giver")
    world.user("someone")
    world.role("pm", "variation.raise")
    before = _epoch(world)
    with world.admin.begin() as c:  # ops SQL: no app.org_id bound
        c.execute(
            text(
                "INSERT INTO shasmi.role_assignments (id, org_id, user_id, role_id, scope_kind, scope_id, "
                "granted_by, reason) VALUES (:id, :o, :u, :r, 'ORG', :o, :g, 'ops')"
            ),
            {
                "id": uuid.uuid4(),
                "o": world.org,
                "u": world.users["someone"],
                "r": world.roles["pm"],
                "g": world.users["giver"],
            },
        )
        assert c.execute(text("SELECT current_setting('app.org_id', true)")).scalar() in (None, "")
    assert _epoch(world) == before + 1


def _delegate(
    world: World, kind: str, scope: uuid.UUID, keys: list[str], until: datetime, revoked: bool = False
) -> None:
    world.sql(
        "INSERT INTO delegations (id, org_id, from_user_id, to_user_id, scope_kind, scope_id, "
        "permission_keys, valid_until, reason, revoked_at) "
        "VALUES (:id, :o, :f, :t, :k, :s, :keys, :v, 'leave', :rv)",
        id=uuid.uuid4(),
        o=world.org,
        f=world.users["giver"],
        t=world.users["delegate"],
        k=kind,
        s=scope,
        keys=keys,
        v=until,
        rv=datetime.now(UTC) if revoked else None,
    )


def _visible(app_engine: Engine, world: World) -> set[uuid.UUID]:
    with app_engine.begin() as c:
        as_app(c, world.org, world.users["delegate"])
        ids = c.execute(text("SELECT shasmi.visible_project_ids()")).scalar_one()
        rows = {r[0] for r in c.execute(text("SELECT id FROM shasmi.projects"))}
    assert set(ids) == rows  # the policy and the function agree
    return set(ids)


def test_delegations_follow_the_python_rule(world: World, app_engine: Engine) -> None:
    world.user("giver")
    world.user("delegate")
    world.role("pm", "variation.raise")
    p1, p2, p3 = world.project("P1"), world.project("P2"), world.project("P3")
    world.grant("giver", "pm", "PROJECT", p1)
    world.grant("giver", "pm", "PROJECT", p3)
    later = datetime.now(UTC) + timedelta(days=5)
    assert _visible(app_engine, world) == set()
    _delegate(world, "PROJECT", p1, ["variation.raise"], later)  # live, giver holds the key there
    _delegate(world, "PROJECT", p2, ["variation.raise"], later)  # giver holds nothing on P2
    _delegate(world, "PROJECT", p3, ["ipc.certify"], later)  # giver doesn't hold the lent key
    assert _visible(app_engine, world) == {p1}


def test_expired_or_revoked_delegations_give_nothing(world: World, app_engine: Engine) -> None:
    world.user("giver")
    world.user("delegate")
    world.role("pm", "variation.raise")
    p1, p2 = world.project("P1"), world.project("P2")
    world.grant("giver", "pm", "PROJECT", p1)
    world.grant("giver", "pm", "PROJECT", p2)
    _delegate(world, "PROJECT", p1, ["variation.raise"], datetime.now(UTC) - timedelta(minutes=1))
    _delegate(world, "PROJECT", p2, ["variation.raise"], datetime.now(UTC) + timedelta(days=1), revoked=True)
    assert _visible(app_engine, world) == set()


def test_unit_and_org_delegations(world: World, app_engine: Engine) -> None:
    world.user("giver")
    world.user("delegate")
    world.role("pm", "variation.raise")
    uae = world.unit("uae")
    dubai = world.unit("uae.dubai")
    p1 = world.project("P1", unit=dubai)
    world.project("P2")
    world.grant("giver", "pm", "UNIT", uae)
    _delegate(world, "UNIT", dubai, ["variation.raise"], datetime.now(UTC) + timedelta(days=1))
    assert _visible(app_engine, world) == {p1}
    world.grant("giver", "pm", "ORG", world.org)
    _delegate(world, "ORG", world.org, ["variation.raise"], datetime.now(UTC) + timedelta(days=1))
    with app_engine.begin() as c:
        as_app(c, world.org, world.users["delegate"])
        assert c.execute(text("SELECT shasmi.has_org_wide_access()")).scalar_one() is True
        assert {r[0] for r in c.execute(text("SELECT id FROM shasmi.projects"))} == set(
            world.projects.values()
        )


def test_workers_find_claimable_jobs(world: World, admin_engine: Engine) -> None:
    u = world.user("asker")
    now = datetime.now(UTC)
    for status, run_after in (
        ("QUEUED", now - timedelta(seconds=5)),
        ("QUEUED", now + timedelta(hours=1)),
        ("DONE", now - timedelta(hours=1)),
    ):
        world.sql(
            "INSERT INTO jobs (id, org_id, kind, payload, status, requested_by, run_after) "
            "VALUES (:id, :o, 'recalc', '{}', :st, :u, :ra)",
            id=uuid.uuid4(),
            o=world.org,
            st=status,
            u=u,
            ra=run_after,
        )
    with admin_engine.begin() as c:
        c.execute(text("SET LOCAL ROLE shasmi_worker"))
        owners = c.execute(text("SELECT * FROM shasmi_priv.claimable_job_owners(:n, 10)"), {"n": now}).all()
        assert (world.org, u) in {(r[0], r[1]) for r in owners}
        assert c.execute(text("SELECT count(*) FROM shasmi.jobs")).scalar_one() == 0  # RLS still hides rows
    with admin_engine.begin() as c:
        c.execute(text("SET LOCAL ROLE shasmi_app"))
        try:
            c.execute(text("SELECT * FROM shasmi_priv.claimable_job_owners(now(), 10)"))
            raise AssertionError("shasmi_app must not discover jobs")
        except Exception as exc:
            assert "permission denied" in str(exc)
