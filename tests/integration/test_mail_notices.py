"""Email notices on real Postgres (Sprint 3 T7): an estimate-lock request emails who can approve it, the
decision emails who asked, IPC certified (track T3's event, here a fixture) emails the contract team; each
email goes once, nobody is told about their own act, and the company's email list turns an event off."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine

from shasmi.modules.notifications.mail import mail_handlers
from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.uow import Runtime
from shasmi.ports.fakes import FakeClock, FakeNotify

from .api_kit import Api, estimator, make_app
from .conftest import World
from .test_api_approvals import _boss, _priced

APP = "https://app.shasmi.example"


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


@pytest.fixture
def relay_rt(worker_engine: Engine, clock: FakeClock) -> Runtime:
    return Runtime(make_sessions(worker_engine), clock)


def _relay(relay_rt: Runtime, world: World) -> list[tuple[str, str, dict[str, str]]]:
    """One relay pass; the notices for this test's company as (recipient name, template, data)."""
    notify = FakeNotify()
    jobs.relay_outbox(relay_rt, mail_handlers(relay_rt, notify, APP))
    names = {v: k for k, v in world.users.items()}
    return [(names[to], t, d) for org, to, t, d in notify.sent if org == world.org]


def _settings(api: Api, events: list[dict[str, Any]], version: int) -> Any:
    h = api._h(version=version)
    return api.client.put(api.url("/settings/notifications"), json={"events": events}, headers=h)


def test_lock_request_and_decision_email_once_to_the_right_people(
    app: FastAPI, world: World, relay_rt: Runtime
) -> None:
    est = Api(app, world, estimator(world))
    _boss(world)
    world.user("bystander")  # a member who can't approve
    p, _ = _priced(est)
    req = est.post(f"{p}/estimate-lock").json()["approval"]
    sent = _relay(relay_rt, world)
    assert [(to, t) for to, t, _ in sent] == [("boss", "approval.requested")]
    data = sent[0][2]
    assert data["who"] == "est" and data["what"] == "the estimate lock for Tower"
    assert data["link"] == f"Open it in Shasmi: {APP}/#{p}"
    assert _relay(relay_rt, world) == []  # sent once
    boss = Api(app, world, "boss", aal="aal2")
    assert boss.post(f"{p}/approvals/{req['id']}/approve", {}).status_code == 200
    sent = _relay(relay_rt, world)
    assert [(to, t, d["state"]) for to, t, d in sent] == [("est", "approval.decided", "approved")]


def test_the_email_list_turns_an_event_off_and_refuses_unknown_events(
    app: FastAPI, world: World, relay_rt: Runtime
) -> None:
    world.user("admin", org_role="ADMIN")
    admin = Api(app, world, "admin", aal="aal2")
    r = admin.get("/settings/notifications")
    assert r.status_code == 200 and r.headers["ETag"] == '"1"'
    assert {e["event_key"]: e["mail_enabled"] for e in r.json()["events"]} == {
        "approval.requested": True, "approval.decided": True, "post_contract.ipc_certified": True,
    }  # fmt: skip
    off = [{"event_key": "approval.requested", "mail_enabled": False}]
    assert _settings(admin, off, 7).status_code == 412  # stale If-Match
    bad = _settings(admin, [{"event_key": "boq.item_changed", "mail_enabled": True}], 1)
    assert bad.status_code == 422 and "boq.item_changed" in bad.json()["detail"]
    r = _settings(admin, off, 1)
    assert r.status_code == 200, r.text
    assert r.headers["ETag"] == '"2"'
    events = {e["event_key"]: e["mail_enabled"] for e in r.json()["events"]}
    assert events["approval.requested"] is False and events["approval.decided"] is True  # left out: default
    est = Api(app, world, estimator(world))
    _boss(world)
    p, _ = _priced(est)
    assert est.post(f"{p}/estimate-lock").status_code == 201
    assert _relay(relay_rt, world) == []  # the event went through the relay and sent nothing
    assert (
        est.client.put(  # only org.policies.manage may change the list
            est.url("/settings/notifications"), json={"events": off}, headers=est._h(version=2)
        ).status_code
        == 403
    )


def test_ipc_certified_emails_the_contract_team_but_not_the_certifier(
    world: World, relay_rt: Runtime
) -> None:
    pid = world.project("C-1")
    for name, keys in {"qs": ("ipc.prepare",), "acc": ("finance.read",), "pm": ("ipc.certify",)}.items():
        world.user(name)
        world.role(name.upper(), "project.read", *keys)
        world.grant(name, name.upper(), "PROJECT", pid)
    world.user("other")
    body = {"ipc_id": str(uuid.uuid4()), "project_id": str(pid), "number": 3,
            "certified_by": str(world.users["pm"]), "net_certified": "125000.50",
            "currency": "AED"}  # fmt: skip
    event = {"topic": "post_contract.ipc_certified", "org_id": str(world.org), "project_id": str(pid),
             "caused_by": str(uuid.uuid4()), "payload": body}  # fmt: skip
    world.sql(
        "INSERT INTO outbox (id, org_id, topic, payload, created_at) "
        "VALUES (:i, :o, 'post_contract.ipc_certified', CAST(:p AS jsonb), now())",
        i=uuid.uuid4(), o=world.org, p=json.dumps(event),
    )  # fmt: skip
    sent = _relay(relay_rt, world)
    assert sorted(to for to, _, _ in sent) == ["acc", "qs"]
    assert sent[0][2]["amount"] == "AED 125000.50" and sent[0][2]["number"] == "3"
    assert sent[0][2]["project"] == "C-1"
