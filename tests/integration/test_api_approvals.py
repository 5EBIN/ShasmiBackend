"""Estimate lock over HTTP on real Postgres: request, aal2 approval, lock blocks edits, release, stale
requests, four eyes and self-approval mode (re-checked by the DB guard)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI

from shasmi.platform.uow import Runtime

from .api_kit import Api, estimator, make_app
from .conftest import World


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _boss(world: World, *extra: str) -> None:
    world.user("boss")
    world.role("BOSS", "project.read", "estimate.lock", *extra)
    world.grant("boss", "BOSS", "ORG", world.org)


def _priced(api: Api) -> tuple[str, dict[str, Any]]:
    r = api.post("/projects", {"code": "L-1", "name": "Tower", "currency": "AED"})
    p = f"/projects/{r.json()['project']['id']}"
    bill = api.post(f"{p}/bills", {"description": "Bill 1"}).json()["node"]
    item = api.post(
        f"{p}/nodes/{bill['id']}/children",
        {"node_type": "ITEM", "description": "Wall", "unit": "m2", "qty": "2"},
    ).json()["node"]
    r = api.patch(
        f"{p}/items/{item['id']}/pricing", {"pricing_mode": "PLUG", "plug_rate": "50"}, item["version"]
    )
    assert r.status_code == 200, r.text
    return p, r.json()["node"]


def test_lock_needs_aal2_blocks_edits_and_releases(app: FastAPI, world: World) -> None:
    est = Api(app, world, estimator(world))
    _boss(world)
    p, item = _priced(est)
    r = est.post(f"{p}/estimate-lock")
    assert r.status_code == 201, r.text
    req = r.json()["approval"]
    assert (req["state"], Decimal(req["subject_amount"])) == ("SUBMITTED", Decimal(100))
    assert est.post(f"{p}/estimate-lock").status_code == 409
    weak = Api(app, world, "boss")
    assert weak.post(f"{p}/approvals/{req['id']}/approve", {}).json()["type"].endswith("authz/step-up")
    boss = Api(app, world, "boss", aal="aal2")
    r = boss.post(f"{p}/approvals/{req['id']}/approve", {})
    assert r.status_code == 200, r.text
    assert r.json()["approval"]["state"] == "APPROVED" and r.json()["project"]["locked_at"]
    blocked = est.patch(f"{p}/items/{item['id']}/quantity", {"qty": "3"}, item["version"])
    assert blocked.status_code == 409
    assert est.post(f"{p}/estimate-lock/release", {"reason": "addendum"}).status_code == 403
    r = boss.post(f"{p}/estimate-lock/release", {"reason": "Addendum 2"})
    assert r.status_code == 200 and r.json()["project"]["locked_at"] is None
    assert est.patch(f"{p}/items/{item['id']}/quantity", {"qty": "3"}, item["version"]).status_code == 200
    listed = est.get(f"{p}/approvals").json()["items"]
    assert [a["state"] for a in listed] == ["APPROVED"]


def test_change_after_request_makes_it_stale(app: FastAPI, world: World) -> None:
    est = Api(app, world, estimator(world))
    _boss(world)
    p, item = _priced(est)
    req = est.post(f"{p}/estimate-lock").json()["approval"]
    est.patch(f"{p}/items/{item['id']}/quantity", {"qty": "9"}, item["version"])
    assert est.get(f"{p}/approvals/{req['id']}").json()["state"] == "STALE"
    boss = Api(app, world, "boss", aal="aal2")
    assert boss.post(f"{p}/approvals/{req['id']}/approve", {}).status_code == 409
    assert est.post(f"{p}/estimate-lock").status_code == 201  # a fresh request is allowed


def test_four_eyes_and_self_approval_mode(app: FastAPI, world: World) -> None:
    est = Api(app, world, estimator(world))
    _boss(world, "boq.qty.edit")
    p, item = _priced(est)
    boss = Api(app, world, "boss", aal="aal2")
    assert boss.patch(f"{p}/items/{item['id']}/quantity", {"qty": "4"}, item["version"]).status_code == 200
    req = est.post(f"{p}/estimate-lock").json()["approval"]
    url = f"{p}/approvals/{req['id']}"
    assert boss.post(url + "/approve", {}).status_code == 403  # boss changed it
    strict = boss.post(url + "/approve", {"self_approve": True, "reason": "only reviewer today"})
    assert strict.status_code == 403  # STRICT org: the DB guard refuses
    assert boss.post(url + "/approve", {"self_approve": True}).status_code == 422
    world.sql("UPDATE org_settings SET sod_mode = 'SELF_APPROVE' WHERE org_id = :o", o=world.org)
    r = boss.post(url + "/approve", {"self_approve": True, "reason": "only reviewer today"})
    assert r.status_code == 200, r.text
    assert r.json()["approval"]["self_approved"] is True


def test_reject_needs_a_reason(app: FastAPI, world: World) -> None:
    est = Api(app, world, estimator(world))
    _boss(world)
    p, _ = _priced(est)
    req = est.post(f"{p}/estimate-lock").json()["approval"]
    boss = Api(app, world, "boss", aal="aal2")
    assert boss.post(f"{p}/approvals/{req['id']}/reject", {}).status_code == 422
    r = boss.post(f"{p}/approvals/{req['id']}/reject", {"reason": "Rates too low"})
    assert r.status_code == 200 and r.json()["approval"]["state"] == "REJECTED"
    assert r.json()["project"]["locked_at"] is None
