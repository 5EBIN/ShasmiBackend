"""MFA sign-in and company MFA rules on real Postgres (migration 0014, auth checklist AT-9)."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from shasmi.platform.authz.decide import MFA_REQUIRED, RECENT_NEEDED
from shasmi.platform.uow import Runtime
from shasmi.ports.fakes import FakeClock

from .api_kit import Api, make_app
from .conftest import World, as_app

LIVE_IDP = """
SELECT idp_session_id FROM shasmi_priv.auth_sessions WHERE user_id = :u AND revoked_at IS NULL
"""


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _org(world: World) -> None:
    world.user("owner", org_role="OWNER")
    world.user("owner2", org_role="OWNER")
    world.user("admin", org_role="ADMIN")
    world.user("est")


def _ok(r: object, code: int = 200) -> dict:  # type: ignore[type-arg]
    assert r.status_code == code, r.text  # type: ignore[attr-defined]
    return r.json()  # type: ignore[attr-defined, no-any-return]


def _step_up(r: object) -> str:
    assert r.status_code == 403, r.text  # type: ignore[attr-defined]
    body = r.json()  # type: ignore[attr-defined]
    assert body["type"].endswith("/authz/step-up"), body
    return str(body.get("detail"))


def test_owner_without_a_factor_cant_reach_admin_and_aal_drops_after_unenrol(
    world: World, app: FastAPI
) -> None:
    _org(world)
    owner = Api(app, world, "owner")
    _step_up(owner.get("/admin/members"))
    _step_up(owner.post(f"/admin/members/{world.users['est']}/remove"))
    me = _ok(owner.get("/me/mfa"))
    assert me["floor"] and me["setting"] == "REQUIRED" and me["aal"] == "aal1" and not me["enforced"]
    up = _ok(owner.refresh(owner.token("aal2")))  # enrolled and verified: same sign-in, new token
    assert up["aal"] == "aal2" and "totp" in up["amr"]
    assert _ok(owner.get("/admin/members"))["items"]
    assert _ok(owner.get("/me/mfa"))["recent_proof"] is True
    _ok(owner.refresh(owner.token("aal1")))  # unenrolled: the BFF refreshes at once and aal drops
    _step_up(owner.get("/admin/members"))


def test_refresh_needs_the_same_person(world: World, app: FastAPI, admin_engine: Engine) -> None:
    _org(world)
    owner = Api(app, world, "owner")
    assert owner.refresh(owner.token("aal2", sub=f"sub-{world.users['est']}")).status_code == 401
    bad = owner.client.post(
        "/v1/session/refresh", json={"access_token": owner.token("aal2")}, headers={"Idempotency-Key": "k"}
    )
    assert bad.status_code == 403  # no CSRF token
    assert _ok(owner.client.get("/v1/session"))["aal"] == "aal1"
    _ok(owner.refresh(owner.token("aal2", idp="signed-in-again")))  # confirm it's you: password + code
    with admin_engine.connect() as c:
        idp = c.execute(
            text(LIVE_IDP),
            {"u": world.users["owner"]},
        ).scalar_one()
    assert idp == "signed-in-again"


def test_admin_changes_need_a_proof_in_the_last_15_minutes(
    world: World, app: FastAPI, clock: FakeClock
) -> None:
    _org(world)
    stale = Api(app, world, "owner", "aal2", proved=clock.now() - timedelta(minutes=20))
    assert _ok(stale.get("/admin/members"))["items"]  # reading is fine
    assert _step_up(stale.post(f"/admin/members/{world.users['est']}/suspend")) == RECENT_NEEDED
    _ok(stale.refresh(stale.token("aal2", clock.now())))  # verified the factor again
    _ok(stale.post(f"/admin/members/{world.users['est']}/suspend"))


def test_rules_resolve_most_specific_first_with_grace_and_exceptions(
    world: World, app: FastAPI, clock: FakeClock
) -> None:
    _org(world)
    p1 = world.project("P-1")
    world.role("EST", "project.read")
    world.grant("est", "EST", "ORG", world.org)
    world.sql(
        "UPDATE org_memberships SET joined_at = :t WHERE user_id = :u",
        t=clock.now() - timedelta(days=2),
        u=world.users["est"],
    )
    owner = Api(app, world, "owner", "aal2")
    est_id = str(world.users["est"])
    company = _ok(owner.post("/admin/mfa/policies", {"target_kind": "ORG", "setting": "REQUIRED"}), 201)
    assert company["target_id"] == str(world.org) and company["grace_days"] == 7
    est = Api(app, world, "est")
    assert _ok(est.get(f"/projects/{p1}"))  # joined today: inside the 7-day grace
    status = _ok(owner.get("/admin/mfa/status", user_id=est_id))
    assert status["source"] == "ORG" and not status["enforced"] and status["grace_until"]
    person = _ok(
        owner.post(
            "/admin/mfa/policies",
            {"target_kind": "USER", "target_id": est_id, "setting": "REQUIRED", "grace_days": 0},
        ),
        201,
    )
    assert _step_up(est.get(f"/projects/{p1}")) == MFA_REQUIRED
    assert _ok(est.get("/me/mfa"))["enforced"] is True  # the status route still answers
    exc = _ok(
        owner.post("/admin/mfa/exceptions", {"user_id": est_id, "days": 3, "reason": "phone broken"}), 201
    )
    assert _ok(est.get(f"/projects/{p1}"))
    assert _ok(owner.get("/admin/mfa/exceptions", live=True))["items"][0]["id"] == exc["id"]
    _ok(owner.post(f"/admin/mfa/exceptions/{exc['id']}/revoke"))
    _step_up(est.get(f"/projects/{p1}"))
    _ok(owner.patch(f"/admin/mfa/policies/{person['id']}", {"setting": "OFF"}, person["version"]))
    assert _ok(owner.get("/admin/mfa/status", user_id=est_id))["setting"] == "OFF"
    assert _ok(est.get(f"/projects/{p1}"))
    dup = owner.post("/admin/mfa/policies", {"target_kind": "USER", "target_id": est_id, "setting": "OFF"})
    assert dup.status_code == 409
    assert len(_ok(owner.get("/admin/mfa/policies"))["items"]) == 2
    changes = _ok(owner.get("/admin/audit/changes"))["items"]
    assert any(c["tbl"] == "mfa_exceptions" for c in changes)


def test_floor_cant_be_excused_and_only_totp_ships(world: World, app: FastAPI) -> None:
    _org(world)
    owner = Api(app, world, "owner", "aal2")
    r = owner.post(
        "/admin/mfa/exceptions", {"user_id": str(world.users["admin"]), "days": 5, "reason": "x y z"}
    )
    assert r.status_code == 403
    me = owner.post(
        "/admin/mfa/exceptions", {"user_id": str(world.users["owner"]), "days": 5, "reason": "x y z"}
    )
    assert me.status_code == 403
    off = _ok(
        owner.post(
            "/admin/mfa/policies",
            {"target_kind": "USER", "target_id": str(world.users["admin"]), "setting": "OFF"},
        ),
        201,
    )
    status = _ok(owner.get("/admin/mfa/status", user_id=str(world.users["admin"])))
    assert status["setting"] == "REQUIRED" and status["source"] == "floor" and off["setting"] == "OFF"
    settings = _ok(owner.get("/admin/settings"))
    assert settings["mfa_factors"] == ["totp"]
    bad = owner.patch("/admin/settings", {"mfa_factors": ["totp", "phone"]}, settings["version"])
    assert bad.status_code == 422


def test_lost_factor_reset_by_a_second_owner_never_by_yourself(world: World, app: FastAPI) -> None:
    _org(world)
    owner2 = Api(app, world, "owner2", "aal2")
    owner_id = str(world.users["owner"])
    self_reset = owner2.post(
        "/admin/mfa/recoveries",
        {"user_id": str(world.users["owner2"]), "method": "SECOND_OWNER", "reason": "lost"},
    )
    assert self_reset.status_code == 403
    done = _ok(
        owner2.post(
            "/admin/mfa/recoveries", {"user_id": owner_id, "method": "SECOND_OWNER", "reason": "new phone"}
        ),
        201,
    )
    assert done["status"] == "APPROVED" and done["approved_by"] == str(world.users["owner2"])
    with world.admin.connect() as c:
        topics = (
            c.execute(text("SELECT topic FROM shasmi.outbox WHERE org_id = :o"), {"o": world.org})
            .scalars()
            .all()
        )
    assert "identity.mfa_reset_approved" in topics
    admin = Api(app, world, "admin", "aal2")
    r = admin.post(
        "/admin/mfa/recoveries", {"user_id": owner_id, "method": "SECOND_OWNER", "reason": "lost it"}
    )
    assert r.status_code == 403  # only an Owner resets an Owner
    support = admin.post(
        "/admin/mfa/recoveries",
        {
            "user_id": str(world.users["est"]),
            "method": "SUPPORT_CHECK",
            "reason": "lost",
            "evidence_ref": "T-1",
        },
    )
    assert _ok(support, 201)["status"] == "PENDING"
    assert len(_ok(owner2.get("/admin/mfa/recoveries"))["items"]) == 2


def test_admin_tables_refuse_aal1_writes_in_the_database(world: World, app_engine: Engine) -> None:
    _org(world)
    owner = world.users["owner"]
    rid = world.role("VIEW", "project.read")
    insert = text(
        "INSERT INTO shasmi.role_assignments (id, org_id, user_id, role_id, scope_kind, scope_id, granted_by,"
        " reason) VALUES (:id, :o, :u, :r, 'ORG', :o, :g, 'db floor')"
    )
    args = {"id": uuid.uuid4(), "o": world.org, "u": world.users["est"], "r": rid, "g": owner}
    with app_engine.connect() as c, c.begin():
        as_app(c, world.org, owner)
        with pytest.raises(DBAPIError):
            c.execute(insert, args)
    with app_engine.connect() as c, c.begin():
        as_app(c, world.org, owner)
        c.execute(text("SELECT set_config('app.aal', 'aal2', true)"))
        c.execute(insert, args)


def test_password_again_without_the_code_never_passes_the_recent_check(
    world: World, app: FastAPI, clock: FakeClock
) -> None:
    _org(world)
    owner = Api(app, world, "owner", "aal2", proved=clock.now() - timedelta(minutes=20))
    _ok(owner.refresh(owner.token("aal1", clock.now(), idp="password-only")))  # signed in again, no code
    assert _ok(owner.client.get("/v1/session"))["aal"] == "aal1"
    _step_up(owner.post(f"/admin/members/{world.users['est']}/suspend"))


def test_company_sets_the_window_and_trusted_device_days(
    world: World, app: FastAPI, clock: FakeClock
) -> None:
    _org(world)
    p1 = world.project("P-1")
    world.role("EST", "project.read")
    world.grant("est", "EST", "ORG", world.org)
    owner = Api(app, world, "owner", "aal2", proved=clock.now())
    settings = _ok(owner.get("/admin/settings"))
    assert (settings["step_up_minutes"], settings["mfa_trusted_device_days"]) == (15, 0)
    assert owner.patch("/admin/settings", {"step_up_minutes": 0}, settings["version"]).status_code == 422
    changed = _ok(
        owner.patch(
            "/admin/settings", {"step_up_minutes": 30, "mfa_trusted_device_days": 7}, settings["version"]
        )
    )
    assert changed["step_up_minutes"] == 30
    late = Api(app, world, "owner", "aal2", proved=clock.now() - timedelta(minutes=20))
    _ok(late.post(f"/admin/members/{world.users['est']}/suspend"))  # 20 minutes is inside 30
    _ok(late.post(f"/admin/members/{world.users['est']}/reactivate"))
    _ok(
        owner.post("/admin/mfa/policies", {"target_kind": "ORG", "setting": "REQUIRED", "grace_days": 0}), 201
    )
    world.sql("UPDATE org_memberships SET joined_at = :t", t=clock.now() - timedelta(days=1))
    est = Api(app, world, "est", "aal2", proved=clock.now())  # code on this device: trust cookie set
    assert est.client.cookies.get("__Host-shasmi_mfa_trust")
    est.client.cookies.delete("__Host-shasmi_session")
    again = est.client.post(
        "/v1/session",
        json={"access_token": est.token("aal1"), "company": world.slug},
        headers={"Idempotency-Key": "t"},
    )
    assert _ok(again, 201)["mfa_trusted"] is True and again.json()["aal"] == "aal1"
    est.csrf = again.json()["csrf_token"]
    assert _ok(est.get(f"/projects/{p1}"))  # the rule is met by the trusted device
    stranger = Api(app, world, "est")  # another device: no cookie
    assert _step_up(stranger.get(f"/projects/{p1}")) == MFA_REQUIRED
