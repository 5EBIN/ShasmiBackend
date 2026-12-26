"""Cash flow over HTTP on real Postgres (Sprint 3 T9): 404 before the contract is frozen, the plan and the
payment delay under one version, the forecast from the contract's own IPC rules (advance received and
repaid, retention capped), a certified IPC as the actual, and earned value."""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi import FastAPI

from shasmi.platform.uow import Runtime

from .api_kit import Api, make_app
from .conftest import World
from .test_api_post_contract import _ipc, _people, _put, _tender


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def test_cashflow_from_the_contract_rules(app: FastAPI, world: World) -> None:
    _people(world)
    world.role("PLAN", "project.read", "finance.read", "cashflow.edit")
    world.user("planner")
    world.grant("planner", "PLAN", "ORG", world.org)
    est, qs, plan = Api(app, world, "est"), Api(app, world, "qs"), Api(app, world, "planner")
    eng = Api(app, world, "eng", aal="aal2")
    p, item, rev = _tender(est)
    cf = f"{p}/cashflow"
    assert plan.get(cf).status_code == 404
    assert plan.patch(f"{cf}/settings", {"payment_delay_days": 30}, 1).status_code == 404

    freeze = {
        "revision_id": rev,
        "contract_sum": "420000",
        "advance_amount": "42000",
        "rules": {"retention_cap_pct": "5"},
    }
    assert eng.post(f"{p}/contract/freeze", freeze).status_code == 201
    r = plan.get(cf)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["months"], body["version"], body["settings"]) == (
        [],
        1,
        {"payment_delay_days": None, "start_month": None},
    )

    months = [
        {"month": "2027-01", "planned_value": "100000"},
        {"month": "2027-02", "planned_value": "200000"},
        {"month": "2027-03", "planned_value": "120000"},
    ]
    assert _put(plan, f"{cf}/plan", {"months": months + months[:1]}, 1).status_code == 422
    assert _put(qs, f"{cf}/plan", {"months": months}, 1).status_code == 403  # no cashflow.edit
    r = _put(plan, f"{cf}/plan", {"months": months}, 1)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"] == 2 and r.headers["etag"] == '"2"'
    cash = {
        m["month"]: Decimal(m["cash_in_forecast"]) for m in body["months"] if Decimal(m["cash_in_forecast"])
    }
    # Contract payment period (56 days, FIDIC 14.7) until the cash flow sets its own delay.
    assert cash == {"2027-01": 42000, "2027-03": 65000, "2027-04": 172000, "2027-05": 120000}
    assert Decimal(body["months"][-1]["cumulative_forecast"]) == 399000
    assert Decimal(body["months"][-1]["retention_held"]) == 21000

    assert plan.patch(f"{cf}/settings", {"payment_delay_days": 30}, 1).status_code == 412
    r = plan.patch(f"{cf}/settings", {"payment_delay_days": 15, "start_month": "2026-12"}, 2)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["settings"] == {"payment_delay_days": 15, "start_month": "2026-12"} and body["version"] == 3
    assert body["months"][0]["month"] == "2026-12"
    assert Decimal(body["months"][0]["cash_in_forecast"]) == 42000  # advance in the first month
    feb = next(m for m in body["months"] if m["month"] == "2027-02")
    assert Decimal(feb["cash_in_forecast"]) == 65000  # January's certificate, 15 days on

    _ipc(
        qs, eng, p, "2027-01-31", [{"boq_item_id": item["Excavate"], "basis": "QTY", "internal_qty": "1000"}]
    )
    body = plan.get(cf).json()
    jan = next(m for m in body["months"] if m["month"] == "2027-01")
    assert Decimal(jan["certified_value"]) == 20000
    r = plan.get(f"{cf}/earned-value")
    assert r.status_code == 200, r.text
    ev = r.json()
    assert ev["actual_cost"] is None and ev["as_of"] == body["as_of"]
    # The app clock is the real time of the run, so the expected figures follow it.
    now = ev["as_of"][:7]
    assert Decimal(ev["planned_value"]) == sum(
        Decimal(m["planned_value"]) for m in months if m["month"] <= now
    )
    assert Decimal(ev["earned_value"]) == (20000 if ev["as_of"] >= "2027-01-31" else 0)

    r = _put(plan, f"{cf}/plan", {"months": months[1:]}, 3)
    assert r.status_code == 200, r.text
    assert [m["month"] for m in r.json()["months"] if Decimal(m["planned_value"])] == ["2027-02", "2027-03"]
