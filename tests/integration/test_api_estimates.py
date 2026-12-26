"""Alternative estimates and the deep revision compare over HTTP on real Postgres (Sprint 3 T1): options
from the live BOQ and from a revision, eight open at most, one selected; compare of BOQ lines, build-ups
and resources whose causes add up exactly to the change in the tender total; net cost redaction; the
variance report export run by the worker; BOLA across projects."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine

from shasmi.modules.job_registry import job_handlers
from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.uow import Runtime

from .api_kit import Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _res(b: Boq, code: str, cat: str, rate: str) -> dict[str, Any]:
    r = b.api.post(f"{b.p}/resources", {"resource_code": code, "category": cat, "description": code,
                                        "unit": "u", "base_rate": rate})  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()["resource"]


def _tender(b: Boq) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """A1 priced from a build-up (cement and labour), A2 a plug rate."""
    cement, labour = _res(b, "M1002", "M", "300"), _res(b, "L1001", "L", "15")
    bill = b.bill()
    a1 = b.price(b.child(bill["id"], qty="10", ref_code="A1", unit="m3"), pricing_mode="WORKSHEET").json()[
        "node"
    ]
    ws = f"{b.p}/items/{a1['id']}/worksheet/lines"
    for res, f in ((cement, "0.35"), (labour, "2")):
        r = b.api.post(ws, {"line_type": "RESOURCE", "resource_id": res["id"], "formula_expr": f})
        assert r.status_code == 201, r.text
    a2 = b.child(bill["id"], qty="2", ref_code="A2")
    b.price(a2, pricing_mode="PLUG", plug_rate="5")
    return bill, b.node(a1["id"]), b.node(a2["id"]), cement


def _sum(causes: dict[str, str]) -> Decimal:
    return sum((Decimal(v) for v in causes.values()), Decimal(0))


def test_options_lifecycle_and_limit(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    _tender(b)
    rev = b.api.post(f"{b.p}/revisions", {"label": "Rev 1"}).json()["revision"]
    live = b.api.post(f"{b.p}/options", {"name": "Option A: in situ", "note": "base scheme"})
    assert live.status_code == 201, live.text
    a = live.json()["option"]
    assert a["option_no"] == 1 and a["status"] == "DRAFT" and a["gross_total"] == rev["gross_total"]
    assert a["snapshot_id"] != rev["snapshot_id"] and live.headers["etag"] == '"1"'
    from_rev = b.api.post(f"{b.p}/options", {"name": "Option B", "from_revision_id": rev["id"]}).json()[
        "option"
    ]
    assert from_rev["snapshot_id"] == rev["snapshot_id"] and from_rev["option_no"] == 2
    assert (
        b.api.post(f"{b.p}/options", {"name": "x", "from_revision_id": str(uuid.uuid4())}).status_code == 404
    )

    sel = b.api.patch(f"{b.p}/options/{a['id']}", {"status": "SELECTED"}, 1)
    assert (
        sel.status_code == 200
        and sel.json()["option"]["status"] == "SELECTED"
        and sel.headers["etag"] == '"2"'
    )
    assert b.api.patch(f"{b.p}/options/{a['id']}", {"name": "late"}, 1).status_code == 412
    b.api.patch(f"{b.p}/options/{from_rev['id']}", {"status": "SELECTED", "name": "Option B: precast"}, 1)
    listed = b.api.get(f"{b.p}/options").json()["items"]
    assert [(o["option_no"], o["status"]) for o in listed] == [(1, "DRAFT"), (2, "SELECTED")]
    assert listed[1]["name"] == "Option B: precast"
    assert b.api.patch(f"{b.p}/options/{a['id']}", {"name": None}, 3).status_code == 422

    for n in range(3, 9):
        assert b.api.post(f"{b.p}/options", {"name": f"Option {n}"}).status_code == 201
    assert b.api.post(f"{b.p}/options", {"name": "ninth"}).status_code == 409
    gone = b.api.patch(f"{b.p}/options/{a['id']}", {"status": "DISCARDED"}, 3).json()["option"]
    assert b.api.post(f"{b.p}/options", {"name": "ninth"}).json()["option"]["option_no"] == 9
    assert b.api.patch(f"{b.p}/options/{a['id']}", {"status": "DRAFT"}, gone["version"]).status_code == 409
    page = b.api.get(f"{b.p}/options", limit=4).json()
    assert len(page["items"]) == 4 and page["next_cursor"]


def test_compare_boq_buildups_resources_adds_up(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    bill, a1, a2, cement = _tender(b)
    old = b.api.post(f"{b.p}/revisions", {"label": "Rev 1"}).json()["revision"]
    b.api.patch(f"{b.p}/items/{a1['id']}/quantity", {"qty": "12"}, a1["version"])
    up = b.api.patch(f"{b.p}/resources/{cement['id']}", {"base_rate": "320"}, cement["version"])
    assert up.status_code == 200, up.text
    b.api.delete(f"{b.p}/nodes/{a2['id']}", a2["version"])
    b.price(b.child(bill["id"], qty="3", ref_code="A3"), pricing_mode="PLUG", plug_rate="7.5")
    new = b.api.post(f"{b.p}/options", {"name": "Option B"}).json()["option"]

    assert b.api.get(f"{b.p}/revisions/{uuid.uuid4()}/compare", against=old["id"]).status_code == 404
    got = b.api.get(f"{b.p}/revisions/{new['id']}/compare", against=old["id"])
    assert got.status_code == 200, got.text
    rep = got.json()
    change = Decimal(rep["base_total"]) - Decimal(rep["against_total"])
    assert change == Decimal(new["gross_total"]) - Decimal(old["gross_total"]) and change != 0
    assert _sum(rep["by_cause"]) == change  # exact, to the last decimal
    assert sum(Decimal(x["effect"]) for x in rep["items"]) == change
    keys = {x["key"]: x for x in rep["items"]}
    assert set(keys) == {"A1", "A2", "A3"} and keys["A2"]["change"] == "REMOVED"
    assert keys["A1"]["old_qty"] == "10.000000" and keys["A1"]["new_qty"] == "12.000000"
    assert Decimal(rep["by_cause"]["QUANTITY"]) > 0 and Decimal(rep["by_cause"]["RATE"]) > 0
    assert rep["by_cause"]["REMOVED"] == "-10.0000" and rep["by_cause"]["ADDED"] == "22.5000"
    one = b.api.get(f"{b.p}/revisions/{new['id']}/compare", against=old["id"], limit=1).json()
    assert len(one["items"]) == 1 and one["next_cursor"] and one["by_cause"] == rep["by_cause"]

    builds = b.api.get(f"{b.p}/revisions/{new['id']}/compare", against=old["id"], scope="BUILDUPS").json()
    line = next(x for x in builds["items"] if x["key"] == "A1 / M1002")
    assert line["fields"] == ["line_amount"] and Decimal(line["new_rate"]) > Decimal(line["old_rate"])
    assert builds["by_cause"] == rep["by_cause"]
    res = b.api.get(f"{b.p}/revisions/{new['id']}/compare", against=old["id"], scope="RESOURCES").json()
    m = next(x for x in res["items"] if x["key"] == "M1002")
    assert "base_rate" in m["fields"] and m["old_rate"] == "300.00000000" and m["new_rate"] == "320.00000000"

    world.user("qs")
    world.role("QS", "project.read")
    world.grant("qs", "QS", "ORG", world.org)
    qs = Api(app, world, "qs")
    hid = qs.get(f"{b.p}/revisions/{new['id']}/compare", against=old["id"], scope="RESOURCES").json()
    assert all("old_rate" not in x and "effect" not in x for x in hid["items"])
    assert all("base_rate" not in x["fields"] for x in hid["items"])
    assert (
        _sum(qs.get(f"{b.p}/revisions/{new['id']}/compare", against=old["id"]).json()["by_cause"]) == change
    )
    assert "net_total" not in qs.get(f"{b.p}/options").json()["items"][0]
    assert qs.post(f"{b.p}/options", {"name": "x"}).status_code == 403

    world.sql("UPDATE snapshots SET detail_kept = false WHERE id = :s", s=old["snapshot_id"])
    deep = b.api.get(f"{b.p}/revisions/{new['id']}/compare", against=old["id"], scope="BUILDUPS")
    assert deep.status_code == 422
    other = Boq(b.api, "B-2")
    assert b.api.get(f"{other.p}/revisions/{new['id']}/compare", against=old["id"]).status_code == 404


@pytest.mark.parametrize("fmt", ["xlsx", "csv", "pdf"])
def test_variance_report_export(
    world: World, app: FastAPI, rt: Runtime, worker_engine: Engine, fmt: str
) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    _, a1, _, _ = _tender(b)
    old = b.api.post(f"{b.p}/revisions", {"label": "Rev 1"}).json()["revision"]
    b.api.patch(f"{b.p}/items/{a1['id']}/quantity", {"qty": "11"}, a1["version"])
    new = b.api.post(f"{b.p}/revisions", {"label": "Addendum 1"}).json()["revision"]
    url = f"{b.p}/revisions/{new['id']}/compare/exports"
    assert b.api.post(url, {"against": str(uuid.uuid4()), "format": fmt}).status_code == 404
    job = b.api.post(url, {"against": old["id"], "format": fmt})
    assert job.status_code == 202, job.text
    jid = job.json()["id"]
    assert job.headers["location"].endswith(f"/jobs/{jid}") and job.json()["kind"] == "EXPORT"
    worker = Runtime(make_sessions(worker_engine), rt.clock)
    assert jobs.run_due(worker, job_handlers(app.state.adapters)).get("DONE") == 1
    done = b.api.get(f"{b.p}/jobs/{jid}").json()
    assert done["status"] == "DONE" and done["result"]["file_name"].endswith(f".{fmt}"), done
    data = b.api.get(f"{b.p}/jobs/{jid}/file").content
    assert len(data) == done["result"]["size_bytes"] > 0
    if fmt == "csv":
        text = data.decode("utf-8-sig")
        assert "Change in the tender total" in text and "Quantity" in text
