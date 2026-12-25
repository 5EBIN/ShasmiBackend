"""Sync and suggestion routes over HTTP on real Postgres: leases with Idempotency-Key replay, own-device
and project checks, quarantine, upload needs a device session, suggestions accepted as a command."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI

from shasmi.ml.suggestions import Suggestion, propose
from shasmi.platform.uow import Runtime

from .api_kit import ALL_EDIT, Api, estimator, make_app
from .conftest import FakeClock, World, caller


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _device(world: World, user: str, clock: FakeClock) -> str:
    did = uuid.uuid4()
    now = clock.now()
    world.sql(
        "INSERT INTO devices (id, org_id, user_id, public_key, last_online_at, grace_until) "
        "VALUES (:id, :o, :u, :k, :now, :g)",
        id=did, o=world.org, u=world.users[user], k=b"\x01" * 32, now=now, g=now + timedelta(days=14),
    )  # fmt: skip
    return str(did)


def test_checkout_lease_round_trip(app: FastAPI, world: World, clock: FakeClock) -> None:
    est = Api(app, world, estimator(world, "est", *ALL_EDIT, "sync.checkout"))
    p = est.post("/projects", {"code": "S-1", "name": "Tower", "currency": "AED"}).json()["project"]["id"]
    q = est.post("/projects", {"code": "S-2", "name": "Mall", "currency": "AED"}).json()["project"]["id"]
    dev = _device(world, "est", clock)
    url = f"/projects/{p}/checkouts"
    first = est.post(url, {"device_id": dev}, key="lease-1")
    assert first.status_code == 201, first.text
    again = est.post(url, {"device_id": dev}, key="lease-1")
    assert again.json() == first.json() and again.headers["Idempotent-Replayed"] == "true"
    assert est.post(url, {"device_id": dev}).status_code == 409  # one live lease per scope
    lease = first.json()["id"]
    assert est.post(f"/projects/{q}/checkouts/{lease}/renew", {"device_id": dev}).status_code == 404
    assert est.post(f"{url}/{lease}/renew", {"device_id": dev}).status_code == 200
    assert est.post(f"{url}/{lease}/release", {"device_id": dev}).json() == {"released": True}
    assert est.get(f"/devices/{dev}/quarantine").json() == {"entries": []}
    world.user("other")
    other = Api(app, world, "other")
    assert other.get(f"/devices/{dev}/quarantine").status_code == 404
    up = est.client.post(
        est.url("/sync/packages"),
        content=b"PK",
        headers=est._h() | {"Content-Type": "application/octet-stream"},
    )
    assert up.status_code == 403  # this session has no registered device


def test_suggestion_accept_and_dismiss(app: FastAPI, world: World, rt: Runtime) -> None:
    est = Api(app, world, estimator(world, "est", *ALL_EDIT, "suggestion.accept"))
    p = est.post("/projects", {"code": "S-3", "name": "Tower", "currency": "AED"}).json()["project"]
    pid = uuid.UUID(p["id"])

    def suggest(name: str) -> Suggestion:
        s = Suggestion.model_validate({
            "id": uuid.uuid4(), "org_id": world.org, "project_id": pid, "kind": "CLASSIFY_ITEM",
            "subject_id": None, "explanation": "from the drawing title", "model": "fake-1", "score": "0.8",
            "created_at": datetime.now(UTC),
            "proposal": {"type": "project.update", "version": 1, "project_id": pid,
                         "expected_version": p["version"], "payload": {"name": name}},
        })  # fmt: skip
        propose(rt, caller(world, "est"), [s])
        return s

    a, b = suggest("Tower A"), suggest("Tower B")
    listed = est.get(f"/projects/{pid}/suggestions").json()["suggestions"]
    assert {s["id"] for s in listed} == {str(a.id), str(b.id)}
    r = est.post(f"/suggestions/{a.id}/accept")
    assert r.status_code == 200, r.text
    assert r.json()["result"]["project"]["name"] == "Tower A"
    assert est.post(f"/suggestions/{a.id}/accept").status_code == 409  # already decided
    assert est.post(f"/suggestions/{b.id}/dismiss").json() == {"status": "DISMISSED"}
    assert est.get(f"/projects/{pid}/suggestions").json() == {"suggestions": []}
