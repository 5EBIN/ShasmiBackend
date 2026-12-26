"""Company admin area over HTTP on real Postgres: members, roles, grant hierarchy, branches, project list,
access rules, devices, support, limits, settings, change log and access review."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from shasmi.platform.uow import Runtime, UnitOfWork

from .api_kit import Api, make_app
from .conftest import World, caller


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _org(world: World) -> None:
    world.user("owner", org_role="OWNER")
    world.user("admin", org_role="ADMIN")
    world.user("est")
    world.user("qs")


def _ok(r: object, code: int = 200) -> dict:
    assert r.status_code == code, r.text  # type: ignore[attr-defined]
    return r.json()  # type: ignore[attr-defined, no-any-return]


def _role(api: Api, key: str, *perms: str, audience: str = "INTERNAL") -> dict:
    body = {"key": key, "name": key.title(), "audience": audience, "permissions": list(perms)}
    return _ok(api.post("/admin/roles", body), 201)


def _give(
    api: Api, user: uuid.UUID, role: str, kind: str = "ORG", scope: object = None, **kw: object
) -> object:
    body = {"user_id": str(user), "role_id": role, "scope_kind": kind, "reason": "needs it"} | kw
    if scope is not None:
        body["scope_id"] = str(scope)
    return api.post("/admin/assignments", body)


def test_admin_keys_need_tier_and_mfa(world: World, app: FastAPI) -> None:
    _org(world)
    assert Api(app, world, "est", "aal2").get("/admin/members").status_code == 403
    step = Api(app, world, "owner").get("/admin/members")
    assert step.status_code == 403 and step.json()["type"].endswith("authz/step-up")
    members = _ok(Api(app, world, "owner", "aal2").get("/admin/members"))["items"]
    assert {m["tier"] for m in members} == {"OWNER", "ADMIN", "MEMBER"}
    caps = _ok(Api(app, world, "admin").get("/me/capabilities"))
    assert "org.members.manage" in caps["step_up"] and "support.grant" not in caps["step_up"]
    assert caps["tier"] == "ADMIN"


def test_owner_rules_on_tiers(world: World, app: FastAPI) -> None:
    _org(world)
    owner, admin = Api(app, world, "owner", "aal2"), Api(app, world, "admin", "aal2")
    o, a, e = (str(world.users[n]) for n in ("owner", "admin", "est"))
    assert admin.post(f"/admin/members/{o}/suspend").status_code == 403  # Admins can't touch Owners
    assert admin.post(f"/admin/members/{e}/tier", {"tier": "OWNER"}).status_code == 403
    assert owner.post(f"/admin/members/{o}/tier", {"tier": "ADMIN"}).status_code == 403  # not your own
    assert _ok(owner.post(f"/admin/members/{a}/tier", {"tier": "OWNER"}))["member"]["tier"] == "OWNER"
    removed = _ok(owner.post(f"/admin/members/{e}/remove"))["member"]
    assert removed["status"] == "SUSPENDED"
    assert (
        Api(app, world, "owner", "aal2").post(f"/admin/members/{a}/suspend").json()["member"]["status"]
        == "SUSPENDED"
    )


def test_roles_sod_external_tier_keys_and_builtins(world: World, app: FastAPI) -> None:
    _org(world)
    owner = Api(app, world, "owner", "aal2")
    bad = {"key": "XX", "name": "X", "permissions": ["ipc.prepare", "ipc.certify"]}
    assert owner.post("/admin/roles", bad).status_code == 403
    ext = {"key": "EXT", "name": "Ext", "audience": "EXTERNAL", "permissions": ["project.read"]}
    assert owner.post("/admin/roles", ext).status_code == 422
    tier = {"key": "MINI_ADMIN", "name": "Mini", "permissions": ["org.members.manage"]}
    assert owner.post("/admin/roles", tier).status_code == 422
    role = _role(owner, "QS2", "project.read", "boq.qty.edit")
    changed = owner.patch(f"/admin/roles/{role['id']}", {"name": "QS two"}, role["version"])
    assert _ok(changed)["name"] == "QS two" and changed.headers["etag"] == '"2"'
    assert owner.patch(f"/admin/roles/{role['id']}", {"name": "stale"}, 1).status_code == 412
    builtin = uuid.uuid4()
    world.sql(
        "INSERT INTO roles (id, org_id, key, name, is_system) VALUES (:i, :o, 'VIEWER', 'Viewer', true)",
        i=builtin, o=world.org,
    )  # fmt: skip
    assert owner.patch(f"/admin/roles/{builtin}", {"name": "Mine"}, 1).status_code == 409
    clone = _ok(owner.post(f"/admin/roles/{builtin}/clone", {"key": "VIEWER2", "name": "Viewer 2"}), 201)
    assert clone["is_system"] is False
    templates = _ok(owner.get("/admin/role-templates"))["items"]
    assert {"PROJECT_ADMIN", "FINANCE", "DOCUMENT_CONTROLLER"} <= {t["key"] for t in templates}
    assert owner.delete(f"/admin/roles/{role['id']}", 2).status_code == 200


def test_grant_hierarchy(world: World, app: FastAPI) -> None:
    _org(world)
    owner, admin = Api(app, world, "owner", "aal2"), Api(app, world, "admin", "aal2")
    certify = _role(owner, "CERT", "project.read", "ipc.certify")["id"]
    prepare = _role(owner, "PREP", "project.read", "ipc.prepare")["id"]
    est, qs = world.users["est"], world.users["qs"]
    assert _give(admin, est, certify).status_code == 403  # Admin: no approval keys they lack
    assert _give(owner, est, certify).status_code == 201  # Owner: any role
    assert _give(owner, world.users["owner"], prepare).status_code == 403  # never to yourself
    assert _give(admin, est, prepare).status_code == 403  # one person can't prepare and certify
    assert _give(admin, qs, prepare).status_code == 201  # Admin: non-approval roles
    ext_role = _role(owner, "SUB", "quote.submit", audience="EXTERNAL")["id"]
    assert _give(owner, qs, ext_role).status_code == 422  # internal member, external role
    grants = _ok(owner.get("/admin/assignments", user_id=str(est)))["items"]
    revoked = _ok(owner.post(f"/admin/assignments/{grants[0]['id']}/revoke"))
    assert revoked["revoked_at"] is not None
    assert owner.post(f"/admin/assignments/{grants[0]['id']}/revoke").status_code == 409


def test_project_administrator_grants_only_what_they_hold_there(world: World, app: FastAPI) -> None:
    _org(world)
    p1, p2 = world.project("P-1"), world.project("P-2")
    world.user("pa")
    world.role("PA", "project.read", "project.members.manage", "boq.qty.edit")
    world.grant("pa", "PA", "PROJECT", p1)
    owner = Api(app, world, "owner", "aal2")
    qty = _role(owner, "QTY", "project.read", "boq.qty.edit")["id"]
    rates = _role(owner, "RATES", "project.read", "boq.rate.edit")["id"]
    assert (
        Api(app, world, "pa")
        .post(  # project role changes need a second factor (0014)
            f"/projects/{p1}/members",
            {"user_id": str(world.users["qs"]), "role_id": qty, "reason": "joins the job"},
        )
        .json()["type"]
        .endswith("/authz/step-up")
    )
    pa = Api(app, world, "pa", "aal2")
    body = {"user_id": str(world.users["qs"]), "role_id": qty, "reason": "joins the job"}
    added = _ok(pa.post(f"/projects/{p1}/members", body), 201)
    assert added["scope_kind"] == "PROJECT" and added["scope_id"] == str(p1)
    assert pa.post(f"/projects/{p1}/members", body | {"role_id": rates}).status_code == 403
    assert pa.post(f"/projects/{p2}/members", body).status_code == 404  # not their project
    assert len(_ok(pa.get(f"/projects/{p1}/members"))["items"]) == 2
    assert _ok(pa.post(f"/projects/{p1}/members/{added['id']}/revoke"))["revoked_at"]


def test_owners_and_admins_see_every_project_name_only(
    world: World, app: FastAPI, admin_engine: object
) -> None:
    _org(world)
    world.project("P-1")
    world.project("P-2")
    listed = _ok(Api(app, world, "admin", "aal2").get("/admin/projects"))["items"]
    assert {p["code"] for p in listed} == {"P-1", "P-2"} and set(listed[0]) >= {"id", "name", "unit_id"}
    assert Api(app, world, "est", "aal2").get("/admin/projects").status_code == 403
    assert _ok(Api(app, world, "admin").get("/me/capabilities"))["allowed"] == [
        "org.audit.read"
    ]  # HIGH, not CRITICAL


def test_directory_function_is_empty_for_members(world: World, rt: Runtime) -> None:
    _org(world)
    world.project("P-1")
    with UnitOfWork(rt, caller(world, "est")) as uow:
        rows = uow.session.execute(text("SELECT * FROM shasmi_priv.project_directory()")).all()
        hidden = uow.session.execute(text("SELECT count(*) FROM shasmi.projects")).scalar_one()
    assert rows == [] and hidden == 0
    with UnitOfWork(rt, caller(world, "admin")) as uow:
        assert len(uow.session.execute(text("SELECT * FROM shasmi_priv.project_directory()")).all()) == 1
        assert (
            uow.session.execute(text("SELECT count(*) FROM shasmi.projects")).scalar_one() == 0
        )  # floor holds


def test_company_rules_beat_project_grants(world: World, app: FastAPI) -> None:
    _org(world)
    p1 = world.project("P-1")
    world.role("EST", "project.read", "project.edit")
    world.grant("est", "EST", "PROJECT", p1)
    owner = Api(app, world, "owner", "aal2")
    rule = {"name": "Office only", "effect": "READ_ONLY", "allowed_cidrs": ["10.20.0.0/16"]}
    blocked = owner.post("/admin/policies", rule)
    assert blocked.status_code == 409 and "outside the allowed network" in blocked.json()["detail"]
    est_role = str(world.roles["EST"])
    created = _ok(owner.post("/admin/policies", rule | {"applies_role_id": est_role}), 201)
    est = Api(app, world, "est")
    assert est.get(f"/projects/{p1}").status_code == 200
    edit = est.patch(f"/projects/{p1}", {"name": "New"}, 1)
    assert edit.status_code == 403 and "Office only" in edit.json()["detail"]
    caps = _ok(est.get("/me/capabilities", project_id=str(p1)))
    assert caps["blocked"]["project.edit"] == "Office only: outside the allowed network"
    who = str(world.users["est"])
    assert _ok(owner.get("/admin/policies/preview", user_id=who, client_ip="10.20.1.5"))["effect"] is None
    assert (
        _ok(owner.get("/admin/policies/preview", user_id=who, client_ip="8.8.8.8"))["effect"] == "READ_ONLY"
    )
    assert (
        _ok(owner.get("/admin/policies/preview", client_ip="8.8.8.8"))["effect"] is None
    )  # not the owner's role
    world.sql("UPDATE access_policies SET enabled = false WHERE id = :i", i=uuid.UUID(created["id"]))
    world.sql("UPDATE org_memberships SET status = 'SUSPENDED' WHERE user_id = :u", u=world.users["est"])
    assert (
        est.get(f"/projects/{p1}").status_code == 403
    )  # a suspended member's project grant counts for nothing


def test_policy_edit_merges_and_checks(world: World, app: FastAPI) -> None:
    _org(world)
    owner = Api(app, world, "owner", "aal2")
    rule = _ok(
        owner.post(
            "/admin/policies",
            {"name": "Weekdays", "effect": "DENY_ACCESS", "allowed_days": [1, 2, 3, 4, 5, 6, 7]},
        ),
        201,
    )
    assert owner.patch(f"/admin/policies/{rule['id']}", {"allowed_from": "07:00:00"}, 1).status_code == 422
    changed = _ok(owner.patch(f"/admin/policies/{rule['id']}", {"name": "All week"}, 1))
    assert changed["allowed_days"] == [1, 2, 3, 4, 5, 6, 7] and changed["version"] == 2
    assert owner.delete(f"/admin/policies/{rule['id']}", 2).status_code == 200
    assert _ok(owner.get("/admin/policies"))["items"] == []


def test_devices_count_once_approved(world: World, app: FastAPI, rt: Runtime) -> None:
    _org(world)
    dev = uuid.uuid4()
    now = datetime.now(UTC)
    world.sql(
        "INSERT INTO devices (id, org_id, user_id, public_key, last_online_at, grace_until, name) "
        "VALUES (:i, :o, :u, '\\x00', :n, :g, 'Laptop')",
        i=dev, o=world.org, u=world.users["est"], n=now, g=now + timedelta(days=7),
    )  # fmt: skip
    with UnitOfWork(rt, caller(world, "est", device_id=dev, device_registered=True)) as uow:
        assert uow.device_registered() is False
    owner = Api(app, world, "owner", "aal2")
    pending = _ok(owner.get("/admin/devices", state="PENDING"))["items"]
    assert [d["id"] for d in pending] == [str(dev)]
    assert _ok(owner.post(f"/admin/devices/{dev}/approve"))["approved_by"] == str(world.users["owner"])
    with UnitOfWork(rt, caller(world, "est", device_id=dev)) as uow:
        assert uow.device_registered() is True
    assert _ok(owner.post(f"/admin/devices/{dev}/revoke"))["revoked_at"]
    with UnitOfWork(rt, caller(world, "est", device_id=dev)) as uow:
        assert uow.device_registered() is False


def test_units_and_project_moves(world: World, app: FastAPI) -> None:
    _org(world)
    owner = Api(app, world, "owner", "aal2")
    uae = _ok(owner.post("/admin/units", {"key": "uae", "name": "UAE"}), 201)
    dxb = _ok(owner.post("/admin/units", {"key": "dubai", "name": "Dubai", "parent_id": uae["id"]}), 201)
    assert dxb["path"] == "uae.dubai" and dxb["parent_path"] == "uae"
    assert (
        owner.post("/admin/units", {"key": "dubai", "name": "Again", "parent_id": uae["id"]}).status_code
        == 409
    )
    p = world.project("P-1")
    world.user("mover")
    world.role("MOVER", "project.read", "project.move", "project.create")
    world.grant("mover", "MOVER", "ORG", world.org)
    mover = Api(app, world, "mover")
    moved = _ok(mover.post(f"/projects/{p}/move", {"unit_id": dxb["id"], "reason": "Dubai job"}))
    assert moved["project"]["unit_id"] == dxb["id"]
    assert owner.delete(f"/admin/units/{uae['id']}", 1).status_code == 409  # not empty
    assert (
        Api(app, world, "est").post(f"/projects/{p}/move", {"unit_id": None, "reason": "x y z"}).status_code
        == 404
    )


def test_support_limits_settings_audit_and_review(world: World, app: FastAPI) -> None:
    _org(world)
    owner = Api(app, world, "owner", "aal2")
    assert owner.post("/admin/support-grants", {"reason": "Bill 3 totals look wrong"}).status_code == 409
    world.user("helpdesk", status="SUSPENDED")
    app.state.adapters.support.user = world.users["helpdesk"]
    grant = _ok(owner.post("/admin/support-grants", {"reason": "Bill 3 totals look wrong", "hours": 4}), 201)
    assert grant["scope"] == "READ"
    assert (
        Api(app, world, "admin", "aal2").post("/admin/support-grants", {"reason": "nope nope"}).status_code
        == 403
    )
    assert _ok(owner.post(f"/admin/support-grants/{grant['id']}/revoke"))["revoked_at"]
    certify = _role(owner, "CM", "project.read", "ipc.certify")["id"]
    body = {
        "role_id": certify,
        "permission_key": "ipc.certify",
        "max_amount": "5000000.00",
        "currency": "AED",
    }
    limit = _ok(owner.post("/admin/approval-limits", body), 201)
    assert limit["max_amount"] == "5000000.0000"
    bad = {"role_id": certify, "permission_key": "project.read", "max_amount": "1", "currency": "AED"}
    assert owner.post("/admin/approval-limits", bad).status_code == 422
    assert (
        _ok(owner.patch(f"/admin/approval-limits/{limit['id']}", {"max_amount": "2000000"}, 1))["version"]
        == 2
    )
    settings = owner.get("/admin/settings")
    assert settings.headers["etag"] == '"1"'
    assert _ok(owner.patch("/admin/settings", {"offline_grace_days": 3}, 1))["offline_grace_days"] == 3
    assert (
        _give(
            owner,
            world.users["est"],
            certify,
            valid_until=(datetime.now(UTC) + timedelta(days=5)).isoformat(),
        ).status_code
        == 201
    )
    review = _ok(owner.get("/admin/access-review", key="ipc.certify"))["items"]
    assert [r["user_id"] for r in review] == [str(world.users["est"])] and review[0]["expires_soon"]
    tiers = _ok(owner.get("/admin/access-review", key="org.members.manage"))["items"]
    assert {r["source"] for r in tiers} == {"TIER"} and len(tiers) == 2
    changes = _ok(owner.get("/admin/audit/changes", table="role_assignments"))["items"]
    assert changes and changes[0]["actor_user_id"] == str(world.users["owner"])
    assert _ok(owner.get("/admin/plan"))["tier"] == "SHARED"
    assert _ok(owner.get("/admin/sso"))["available"] is False
    assert _ok(owner.get("/admin/billing"))["active_members"] == 4


def test_invitations(world: World, app: FastAPI) -> None:
    _org(world)
    admin = Api(app, world, "admin", "aal2")
    made = _ok(admin.post("/admin/invitations", {"email": " New.Person@Example.com ", "tier": "MEMBER"}), 201)
    assert made["invitation"]["email"] == "new.person@example.com" and len(made["token"]) > 30
    assert admin.post("/admin/invitations", {"email": "a@b.co", "tier": "OWNER"}).status_code == 422
    listed = _ok(admin.get("/admin/invitations"))["items"]
    assert [i["id"] for i in listed] == [made["invitation"]["id"]]
    assert _ok(admin.post(f"/admin/invitations/{listed[0]['id']}/withdraw"))["withdrawn"] is True
    assert _ok(admin.get("/admin/invitations"))["items"] == []


SEARCHES = (
    "SELECT count(*) FROM shasmi.audit_events WHERE org_id = :o AND detail->>'search' = 'member-candidates'"
)


def test_project_admin_finds_people_to_add(world: World, app: FastAPI) -> None:
    _org(world)
    p1, p2 = world.project("P-1"), world.project("P-2")
    world.user("pa")
    world.user("quinn_gone", status="SUSPENDED")
    world.role("PA", "project.read", "project.members.manage")
    world.grant("pa", "PA", "PROJECT", p1)
    pa = Api(app, world, "pa")
    found = _ok(pa.get(f"/projects/{p1}/member-candidates", q="qs@it"))["people"]
    assert found == [{"user_id": str(world.users["qs"]), "name": "qs", "email": "qs@it.test"}]
    assert _ok(pa.get(f"/projects/{p1}/member-candidates", q="quinn"))["people"] == []  # suspended
    assert _ok(pa.get(f"/projects/{p1}/member-candidates", q="%%%"))["people"] == []  # wildcards are literal
    assert pa.get(f"/projects/{p1}/member-candidates", q="qs").status_code == 422  # 3 characters at least
    assert pa.get(f"/projects/{p2}/member-candidates", q="qs@it").status_code == 404  # not their project
    assert Api(app, world, "est").get(f"/projects/{p1}/member-candidates", q="qs@it").status_code == 404
    for i in range(22):
        world.user(f"crowd{i:02d}")
    assert len(_ok(pa.get(f"/projects/{p1}/member-candidates", q="crowd"))["people"]) == 20
    logged = Api(app, world, "owner", "aal2").get(
        "/admin/audit/changes"
    )  # authz log is separate; audit chain below
    assert logged.status_code == 200
    with world.admin.begin() as c:
        n = c.execute(
            text(SEARCHES),
            {"o": world.org},
        ).scalar_one()
    assert n == 4  # every search that ran is logged (refused ones never reach the search)


def test_project_admin_sees_only_roles_they_may_give(world: World, app: FastAPI) -> None:
    _org(world)
    p1, p2 = world.project("P-1"), world.project("P-2")
    world.user("pa")
    world.role("PA", "project.read", "project.members.manage", "boq.qty.edit")
    world.grant("pa", "PA", "PROJECT", p1)
    owner = Api(app, world, "owner", "aal2")
    qty = _role(owner, "QTY", "project.read", "boq.qty.edit")
    _role(owner, "RATES", "project.read", "boq.rate.edit")
    _role(owner, "CERT", "project.read", "ipc.certify")
    pa = Api(app, world, "pa")
    roles = _ok(pa.get(f"/projects/{p1}/grantable-roles"))["roles"]
    assert {r["key"] for r in roles} == {"PA", "QTY"}  # their own role's keys, and a subset of them
    assert set(roles[0]) == {"id", "key", "name", "audience"}  # no permission internals
    assert qty["id"] in {r["id"] for r in roles}
    assert pa.get(f"/projects/{p2}/grantable-roles").status_code == 404
    assert Api(app, world, "est").get(f"/projects/{p1}/grantable-roles").status_code == 404


def test_filtered_lists_take_limit_and_cursor(world: World, app: FastAPI) -> None:
    """The spec gives these lists `limit` and `cursor` beside their filters; the web app sends both (found by
    the S8 browser suite: the filter model refused them as extra inputs, so the screens never loaded)."""
    _org(world)
    owner = Api(app, world, "owner", "aal2")
    _give(owner, world.users["est"], _role(owner, "VIEW", "project.read")["id"])
    for path, kw in (
        ("/admin/assignments", {"include_revoked": "false"}),
        ("/admin/audit/events", {"actor_kind": "USER"}),
        ("/admin/access-review", {"key": "project.read"}),
    ):
        first = _ok(owner.get(path, limit=1, **kw))
        assert len(first["items"]) == 1, path
        if first.get("next_cursor"):
            _ok(owner.get(path, limit=1, cursor=first["next_cursor"], **kw))
        assert owner.get(path, limit=0, **kw).status_code == 422, path  # bounds still hold
        assert owner.get(path, nope="1", **kw).status_code == 422, path  # unknown inputs still refused
