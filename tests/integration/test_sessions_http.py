"""Sessions and require() over HTTP on real Postgres (AT-1, AT-2, AT-3, AT-5, AT-11)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

import pytest
from fastapi import FastAPI, Response
from starlette.testclient import TestClient

from shasmi.platform.errors import install_problem_handlers
from shasmi.platform.http import (
    CSRF_HEADER,
    Authorized,
    HttpSettings,
    Platform,
    install,
    require,
    set_session_cookie,
)
from shasmi.platform.sessions import SessionStore
from shasmi.platform.uow import Caller, Runtime
from shasmi.ports.fakes import FakeClock
from shasmi.ports.protocols import VerifiedIdentity

from .conftest import World

SECRET = b"x" * 32


def identity(sub: str, email: str, aal: str = "aal1") -> VerifiedIdentity:
    return VerifiedIdentity(sub, email, "idp-s", aal, datetime.now(UTC) + timedelta(minutes=5))


@pytest.fixture
def app(rt: Runtime) -> tuple[FastAPI, SessionStore]:
    store = SessionStore(rt.sessions, rt.clock)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    install_problem_handlers(app)
    install(app, Platform(rt, store, HttpSettings(SECRET)))

    @app.get("/v1/orgs/{org_id}/projects/{project_id}/cost")
    def cost(
        auth: Annotated[Authorized, require("cost.net.read", project="project_id")],
    ) -> dict[str, object]:
        return {"project": str(auth.resource.project_id), "classes": sorted(auth.decision.field_classes)}

    @app.post("/v1/orgs/{org_id}/projects/{project_id}/variations")
    def raise_vo(
        caller: Annotated[Caller, require("variation.raise", project="project_id", hold=False)],
    ) -> dict[str, str]:
        return {"user": str(caller.user_id)}

    return app, store


def signed_in(
    app: FastAPI, store: SessionStore, world: World, name: str
) -> tuple[TestClient, str, uuid.UUID]:
    info = store.start(identity(f"sub-{world.users[name]}", f"{name}@it.test"), company=world.slug)
    resp = Response()
    csrf = set_session_cookie(resp, HttpSettings(SECRET), info)
    client = TestClient(app, base_url="https://testserver")
    client.cookies.set("__Host-shasmi_session", resp.headers["set-cookie"].split(";")[0].split("=", 1)[1])
    return client, csrf, info.id


def test_first_sign_in_provisions_by_sub_not_email(app: tuple[FastAPI, SessionStore]) -> None:
    _, store = app
    a = store.start(identity("new-sub-1", "Same@It.test"))
    b = store.start(identity("new-sub-2", "same@it.test"))  # AT-6: same email, other sign-in = other user
    assert a.user_id != b.user_id
    assert store.start(identity("new-sub-1", "same@it.test")).user_id == a.user_id


def test_require_over_http(world: World, app: tuple[FastAPI, SessionStore]) -> None:
    fa, store = app
    world.user("est")
    world.user("sus")
    world.role("EST", "cost.net.read", "variation.raise")
    p1, p2 = world.project("H1"), world.project("H2")
    world.grant("est", "EST", "PROJECT", p1)
    world.grant("sus", "EST", "PROJECT", p1)
    c, csrf, _ = signed_in(fa, store, world, "est")
    base = f"/v1/orgs/{world.org}/projects"
    ok = c.get(f"{base}/{p1}/cost")
    assert ok.status_code == 200 and ok.json()["classes"] == ["NET_COST"]
    assert c.get(f"{base}/{p2}/cost").status_code == 404  # not visible
    assert (
        c.get(f"/v1/orgs/{uuid.uuid4()}/projects/{p1}/cost").status_code == 404
    )  # not this session's org (AT-11; one company per session, migration 0011)
    assert c.post(f"{base}/{p1}/variations").status_code == 403  # no CSRF token (AT-5)
    assert c.post(f"{base}/{p1}/variations", headers={CSRF_HEADER: csrf}).status_code == 200
    s, _, _ = signed_in(
        fa, store, world, "sus"
    )  # suspended after signing in (a suspended person can't sign in)
    world.sql("UPDATE org_memberships SET status = 'SUSPENDED' WHERE user_id = :u", u=world.users["sus"])
    r = s.get(f"{base}/{p1}/cost")
    assert r.status_code == 403 and r.headers["content-type"] == "application/problem+json"  # AT-1
    assert TestClient(fa, base_url="https://testserver").get(f"{base}/{p1}/cost").status_code == 401


def test_sign_out_and_timeouts_end_the_session(
    world: World, app: tuple[FastAPI, SessionStore], clock: FakeClock
) -> None:
    """AT-2 / AT-3: sign-out, sign-out everywhere, idle and absolute timeouts each fail the next request."""
    fa, store = app
    world.user("qs")
    world.role("V", "cost.net.read")
    p = world.project("S1")
    world.grant("qs", "V", "PROJECT", p)
    url = f"/v1/orgs/{world.org}/projects/{p}/cost"

    c, _, sid = signed_in(fa, store, world, "qs")
    assert c.get(url).status_code == 200
    store.end(sid)
    assert c.get(url).status_code == 401

    c1, _, _ = signed_in(fa, store, world, "qs")
    c2, _, _ = signed_in(fa, store, world, "qs")
    assert store.end_all(world.users["qs"]) == 2
    assert c1.get(url).status_code == 401 and c2.get(url).status_code == 401

    c3, _, _ = signed_in(fa, store, world, "qs")
    clock.advance(timedelta(minutes=59))
    assert c3.get(url).status_code == 200  # activity slides the idle window
    clock.advance(timedelta(minutes=61))
    assert c3.get(url).status_code == 401  # idle

    c4, _, _ = signed_in(fa, store, world, "qs")
    for _ in range(14):  # 14 x 55 min = 12 h 50 min
        clock.advance(timedelta(minutes=55))
        c4.get(url)
    assert c4.get(url).status_code == 401  # absolute 12 h, even while active
