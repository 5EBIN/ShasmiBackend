"""One company per sign-in (migration 0011) over HTTP on real Postgres: the session opens only the company
it was signed in for, every other org is 404 even where the person is also a member, and an unknown
company looks the same as one the person isn't in."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from shasmi.platform.uow import Runtime
from shasmi.ports.protocols import VerifiedIdentity

from .api_kit import make_app
from .conftest import World


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _sign_in(app: FastAPI, world: World, name: str, company: str) -> tuple[TestClient, int]:
    client = TestClient(app, base_url="https://testserver")
    token = f"tok.{uuid.uuid4().hex}.{name}"
    ident = VerifiedIdentity(
        f"sub-{world.users[name]}", f"{name}@it.test", "idp", "aal1", datetime.now(UTC) + timedelta(hours=1)
    )
    app.state.adapters.identity.issue(token, ident)
    r = client.post(
        "/v1/session", json={"access_token": token, "company": company}, headers={"Idempotency-Key": "s"}
    )
    return client, r.status_code


def _second_company(world: World, member: str) -> tuple[uuid.UUID, str]:
    org, code = uuid.uuid4(), f"beta-{uuid.uuid4().hex[:8]}"
    world.sql("INSERT INTO orgs (id, name, slug) VALUES (:i, 'Beta', :s)", i=org, s=code)
    world.sql("INSERT INTO org_settings (org_id) VALUES (:i)", i=org)
    world.sql(
        "INSERT INTO org_memberships (org_id, user_id, org_role, status) VALUES (:o, :u, 'MEMBER', 'ACTIVE')",
        o=org, u=world.users[member],
    )  # fmt: skip
    return org, code


def test_session_opens_only_its_company(app: FastAPI, world: World) -> None:
    world.user("dual")  # one person, same email, in two companies
    beta, code = _second_company(world, "dual")
    alpha, status = _sign_in(app, world, "dual", world.slug.upper())  # codes are case-insensitive
    assert status == 201
    me = alpha.get("/v1/session").json()
    assert me["org_id"] == str(world.org)
    assert alpha.get(f"/v1/orgs/{world.org}/projects").status_code == 200
    hidden = alpha.get(f"/v1/orgs/{beta}/projects")
    assert hidden.status_code == 404  # a member there too, but not in this sign-in: looks like nothing
    assert alpha.get(f"/v1/orgs/{uuid.uuid4()}/projects").json()["title"] == hidden.json()["title"]
    b, status = _sign_in(app, world, "dual", code)  # the other company is a separate sign-in
    assert status == 201
    assert b.get(f"/v1/orgs/{beta}/projects").status_code == 200
    assert b.get(f"/v1/orgs/{world.org}/projects").status_code == 404


def test_unknown_company_and_not_a_member_look_the_same(app: FastAPI, world: World) -> None:
    world.user("outsider")
    world.user("insider")
    _, code = _second_company(world, "insider")
    _, not_member = _sign_in(app, world, "outsider", code)
    _, unknown = _sign_in(app, world, "outsider", "no-such-company")
    assert not_member == unknown == 403
    _, bad = _sign_in(app, world, "outsider", "-x")
    assert bad == 422
