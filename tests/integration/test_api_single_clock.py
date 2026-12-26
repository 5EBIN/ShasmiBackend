"""One clock for expiry checks: role grants, delegations and MFA exceptions are live by the app's clock port,
not by Postgres now() (the transaction's start time on the database server). Moving the fake clock past an
end date ends it on the next request, though the database server's clock hasn't reached it."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi import FastAPI

from shasmi.platform.authz.decide import MFA_REQUIRED
from shasmi.platform.uow import Runtime
from shasmi.ports.fakes import FakeClock

from .api_kit import Api, make_app
from .conftest import World
from .test_api_mfa import _ok, _org, _step_up


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def test_grant_and_mfa_exception_end_by_the_app_clock(world: World, app: FastAPI, clock: FakeClock) -> None:
    _org(world)
    p1 = world.project("P-1")
    world.role("EST", "project.read")
    world.grant("est", "EST", "ORG", world.org, valid_until=clock.now() + timedelta(days=5))
    world.sql("UPDATE org_memberships SET joined_at = :t", t=clock.now() - timedelta(days=30))
    owner = Api(app, world, "owner", "aal2")
    est_id = str(world.users["est"])
    _ok(owner.post("/admin/mfa/policies", {"target_kind": "USER", "target_id": est_id, "setting": "REQUIRED",
                                           "grace_days": 0}), 201)  # fmt: skip
    _ok(owner.post("/admin/mfa/exceptions", {"user_id": est_id, "days": 2, "reason": "phone broken"}), 201)
    assert _ok(Api(app, world, "est").get(f"/projects/{p1}"))  # excused for 2 days
    clock.advance(timedelta(days=3))  # past the exception, before the grant ends
    assert _step_up(Api(app, world, "est").get(f"/projects/{p1}")) == MFA_REQUIRED
    assert _ok(Api(app, world, "owner", "aal2").get("/admin/mfa/exceptions", live=True))["items"] == []
    assert _ok(Api(app, world, "est", "aal2").get(f"/projects/{p1}"))
    clock.advance(timedelta(days=3))  # past the grant's end
    assert Api(app, world, "est", "aal2").get(f"/projects/{p1}").status_code in {403, 404}
