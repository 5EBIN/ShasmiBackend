"""Company sign-up, invitation acceptance, the audit trail and support desk sessions over HTTP on real
Postgres (migration 0016): a new company signs up and gets its code, invites someone who joins, an admin
reads the audit trail, and Shasmi support signs in under a grant with aal2 and shows as SUPPORT."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from shasmi.api.routes.session import company_codes
from shasmi.platform.uow import Runtime
from shasmi.ports.protocols import VerifiedIdentity

from .api_kit import Api, make_app
from .conftest import World

CODE = re.compile(r"^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$")


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _token(app: FastAPI, sub: str, email: str, aal: str = "aal1") -> str:
    token = f"tok.{uuid.uuid4().hex}.x"
    now = datetime.now(UTC)
    amr = ("password", "totp") if aal == "aal2" else ("password",)
    ident = VerifiedIdentity(
        sub, email, "idp", aal, now + timedelta(hours=1), amr, now, now if aal == "aal2" else None
    )
    app.state.adapters.identity.issue(token, ident)
    return token


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="https://testserver")


def _h(csrf: str | None = None) -> dict[str, str]:
    h = {"Idempotency-Key": uuid.uuid4().hex}
    return h | ({"X-CSRF-Token": csrf} if csrf else {})


def _sign_up(app: FastAPI, name: str = "Al Noor Contracting LLC") -> tuple[TestClient, dict, str]:
    c = _client(app)
    sub = f"sub-new-{uuid.uuid4().hex[:8]}"
    body = {"access_token": _token(app, sub, f"{sub}@it.test"), "company_name": name, "currency": "AED"}
    r = c.post("/v1/companies", json=body, headers=_h())
    assert r.status_code == 201, r.text
    return c, r.json(), sub


def test_company_codes_are_dns_labels_from_the_name() -> None:
    codes = list(company_codes("Émirates — Steel & Co. (Abu Dhabi) " * 3, tries=3))
    assert len(set(codes)) == 3 and all(CODE.match(c) and len(c) <= 35 for c in codes)
    assert codes[0].startswith("emirates-steel-co-abu-dhabi")
    assert next(company_codes("شركة")).startswith("company-")  # nothing ASCII left: a neutral base


def test_sign_up_invite_join_and_audit_trail(app: FastAPI) -> None:
    owner, made, sub = _sign_up(app)
    code, org = made["company_code"], made["org_id"]
    assert CODE.match(code) and code.startswith("al-noor-contracting-llc-")
    assert made["actor_kind"] == "USER"
    csrf = made["csrf_token"]
    # the Owner signs in again with the issued code, like anyone else (one company per sign-in)
    me = owner.get("/v1/session").json()
    assert me["org_id"] == org
    # invitations are an admin change: the Owner proves the code first (aal2 within the window)
    step = owner.post(
        "/v1/session/refresh",
        json={"access_token": _token(app, sub, f"{sub}@it.test", "aal2")},
        headers=_h(csrf),
    )
    assert step.status_code == 200, step.text
    inv = owner.post(
        f"/v1/orgs/{org}/admin/invitations",
        json={"email": "Joiner@It.Test", "tier": "MEMBER"},
        headers=_h(csrf),
    )
    assert inv.status_code == 201, inv.text
    invite = inv.json()["token"]

    wrong = _client(app).post(
        "/v1/invitations/accept",
        json={"access_token": _token(app, "sub-other", "other@it.test"), "invitation_token": invite},
        headers=_h(),
    )
    assert wrong.status_code == 403  # another email: same answer as a bad token
    joiner = _client(app)
    jt = _token(app, "sub-joiner", "joiner@it.test")
    joined = joiner.post(
        "/v1/invitations/accept", json={"access_token": jt, "invitation_token": invite}, headers=_h()
    )
    assert joined.status_code == 200, joined.text
    assert joined.json()["company_code"] == code and joined.json()["org_id"] == org
    again = _client(app).post(
        "/v1/invitations/accept",
        json={"access_token": _token(app, "sub-joiner", "joiner@it.test"), "invitation_token": invite},
        headers=_h(),
    )
    assert again.status_code == 403  # single use
    assert joiner.get(f"/v1/orgs/{org}/projects").status_code == 200
    assert joiner.get(f"/v1/orgs/{org}/admin/audit/events").status_code == 403  # members don't read it

    trail = owner.get(f"/v1/orgs/{org}/admin/audit/events")
    assert trail.status_code == 200, trail.text
    actions = [e["action"] for e in trail.json()["items"]]
    assert actions[-1] == "org.created" and "org.members.joined" in actions
    assert any(a.startswith("admin.invitation") or a == "org.members.manage" for a in actions)
    only = owner.get(f"/v1/orgs/{org}/admin/audit/events", params={"action": "org.members"}).json()
    assert {e["action"] for e in only["items"]} == {"org.members.joined", "org.members.manage"}
    banner = owner.get(f"/v1/orgs/{org}/me/support-access").json()
    assert banner == {"active": False, "scope": None, "reason": None, "expires_at": None}


def _staff(world: World, name: str = "helpdesk") -> uuid.UUID:
    """A Shasmi support account: a user with a sign-in but no membership in the company."""
    uid = uuid.uuid4()
    world.users[name] = uid
    world.sql(
        "INSERT INTO users (id, email, name) VALUES (:i, :e, :n)", i=uid, e=f"{name}@shasmi.test", n=name
    )
    world.sql(
        "INSERT INTO user_identities (idp_subject, user_id, provider, linked_at) "
        "VALUES (:s, :u, 'supabase', now())",
        s=f"sub-{uid}",
        u=uid,
    )
    return uid


def _grant(world: World, staff: uuid.UUID, scope: str, hours: int = 2) -> uuid.UUID:
    gid = uuid.uuid4()
    world.sql(
        "INSERT INTO support_access_grants (id, org_id, granted_by, support_user_id, scope, reason, "
        "expires_at) VALUES (:i, :o, :g, :s, :sc, 'Bill 3 totals look wrong', "
        "now() + make_interval(hours => :h))",
        i=gid, o=world.org, g=world.users["owner"], s=staff, sc=scope, h=hours,
    )  # fmt: skip
    return gid


def _support(app: FastAPI, world: World, aal: str = "aal2", company: str | None = None) -> object:
    c = _client(app)
    body = {
        "company": company or world.slug,
        "access_token": _token(app, f"sub-{world.users['helpdesk']}", "helpdesk@shasmi.test", aal),
        "reason": "Ticket 4411: totals on bill 3",
    }
    return c, c.post("/v1/session/support", json=body, headers=_h())


def test_support_sessions_need_a_live_grant_and_aal2(app: FastAPI, world: World) -> None:
    world.user("owner", org_role="OWNER")
    world.user("lost")
    staff = _staff(world)
    _, none = _support(app, world)
    assert none.status_code == 403  # no grant: same as an unknown company
    _, unknown = _support(app, world, company="no-such-company")
    assert unknown.status_code == 403
    gid = _grant(world, staff, "READ_WRITE")
    _, weak = _support(app, world, aal="aal1")
    assert weak.status_code == 403  # the authenticator code is required
    c, r = _support(app, world)
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["actor_kind"] == "SUPPORT" and s["org_id"] == str(world.org)
    assert datetime.fromisoformat(s["expires_at"]) <= datetime.now(UTC) + timedelta(hours=2, minutes=1)
    csrf = s["csrf_token"]
    org = world.org
    assert c.get(f"/v1/orgs/{org}/projects").status_code == 200
    owner = Api(app, world, "owner", "aal2")
    banner = owner.get("/me/support-access").json()
    assert banner["active"] is True and banner["scope"] == "READ_WRITE"
    # a lost factor waits for support's identity check; support finishes it
    rec = owner.post(
        "/admin/mfa/recoveries",
        {"user_id": str(world.users["lost"]), "method": "SUPPORT_CHECK", "reason": "new phone",
         "evidence_ref": "T-4411"},
    )  # fmt: skip
    assert rec.status_code == 201, rec.text
    member_try = owner.post(
        f"/admin/mfa/recoveries/{rec.json()['id']}/support-verify", {"evidence_ref": "T-1"}
    )
    assert member_try.status_code == 403  # members never hold the key
    checks = c.get(f"/v1/orgs/{org}/admin/support/identity-checks")
    assert checks.status_code == 200, checks.text
    assert [x["id"] for x in checks.json()["items"]] == [rec.json()["id"]]
    done = c.post(
        f"/v1/orgs/{org}/admin/mfa/recoveries/{rec.json()['id']}/support-verify",
        json={"evidence_ref": "T-4411 video call"},
        headers=_h(csrf),
    )
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "APPROVED" and done.json()["approved_by"] == str(staff)
    trail = owner.get("/admin/audit/events", actor_kind="SUPPORT").json()["items"]
    assert {e["action"] for e in trail} >= {"support.session.start", "support.identity.verify"}
    assert all(e["actor_user_id"] == str(staff) for e in trail)
    # the grant ends: the very next request is refused
    world.sql("UPDATE support_access_grants SET revoked_at = now() WHERE id = :i", i=gid)
    assert c.get(f"/v1/orgs/{org}/projects").status_code in (403, 404)


def test_support_read_grant_cannot_finish_checks(app: FastAPI, world: World) -> None:
    world.user("owner", org_role="OWNER")
    staff = _staff(world)
    _grant(world, staff, "READ")
    c, r = _support(app, world)
    assert r.status_code == 201, r.text
    assert c.get(f"/v1/orgs/{world.org}/admin/support/identity-checks").status_code == 403
