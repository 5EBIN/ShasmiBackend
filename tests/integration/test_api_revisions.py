"""Tender revisions and recalculation jobs over HTTP on real Postgres (Sprint 2 S1): snapshot, list, read,
diff, net cost redaction, BOLA across projects; recalculation queued as one job, run by the worker under
RLS, read back; a locked estimate refuses a recalculation but can still be frozen."""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text

from shasmi.modules.job_registry import job_handlers
from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.uow import Runtime

from .api_kit import ALL_EDIT, Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _priced(b: Boq) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    bill = b.bill()
    a = b.child(bill["id"], qty="10", ref_code="A1", unit="m3")
    c = b.child(bill["id"], qty="2", ref_code="A2")
    a = b.price(a, pricing_mode="PLUG", plug_rate="100").json()["node"]
    b.price(c, pricing_mode="PLUG", plug_rate="5")
    return bill, a, b.node(c["id"])


def test_snapshot_list_read_and_diff(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    bill, a, c = _priced(b)
    r1 = b.api.post(f"{b.p}/revisions", {"label": "Rev 1", "note": "tender issue"})
    assert r1.status_code == 201, r1.text
    rev1 = r1.json()["revision"]
    assert rev1["gross_total"] == "1010.0000" and rev1["net_total"] == "1010.0000"
    assert rev1["status"] == "APPLIED" and rev1["note"] == "tender issue"
    b.api.patch(f"{b.p}/items/{a['id']}/quantity", {"qty": "12"}, a["version"])
    b.api.delete(f"{b.p}/nodes/{c['id']}", c["version"])
    d = b.child(bill["id"], qty="1", ref_code="A3")
    rev2 = b.api.post(f"{b.p}/revisions", {"label": "Addendum 1"}).json()["revision"]
    assert rev2["gross_total"] == "1200.0000"

    listed = b.api.get(f"{b.p}/revisions").json()
    assert [r["label"] for r in listed["items"]] == ["Addendum 1", "Rev 1"] and listed["next_cursor"] is None
    page = b.api.get(f"{b.p}/revisions", limit=1).json()
    assert len(page["items"]) == 1 and page["next_cursor"]
    assert b.api.get(f"{b.p}/revisions/{rev1['id']}").json() == rev1

    diff = b.api.get(f"{b.p}/revisions/{rev2['id']}/diff", against=rev1["id"]).json()
    assert diff["against"] == rev1["id"]
    got = {x["ref"]: x for x in diff["items"]}
    assert [x["ref"] for x in diff["items"]] == ["A1", "A3", "A2"]  # new order, then removed
    assert got["A1"]["change"] == "CHANGED" and got["A1"]["fields"] == ["qty", "gross_total"]
    assert got["A1"]["old_qty"] == "10.000000" and got["A1"]["new_qty"] == "12.000000"
    assert got["A1"]["old_gross_total"] == "1000.0000" and got["A1"]["new_gross_total"] == "1200.0000"
    assert got["A3"]["change"] == "ADDED" and got["A3"]["node_id"] == d["id"] and got["A3"]["old_qty"] is None
    assert got["A2"]["change"] == "REMOVED" and got["A2"]["new_gross_total"] is None
    one = b.api.get(f"{b.p}/revisions/{rev2['id']}/diff", against=rev1["id"], limit=2).json()
    assert len(one["items"]) == 2 and one["next_cursor"]
    same = b.api.get(f"{b.p}/revisions/{rev1['id']}/diff", against=rev1["id"]).json()
    assert same["items"] == []

    with world.admin.connect() as conn:
        sha = conn.execute(
            text("SELECT payload_sha256 FROM shasmi.snapshots WHERE id = :s"), {"s": rev1["snapshot_id"]}
        ).scalar_one()
    assert len(sha) == 32


def test_redaction_viewer_and_other_projects(world: World, app: FastAPI) -> None:
    estimator(world)
    world.user("viewer")
    world.role("VIEW", "project.read")
    world.grant("viewer", "VIEW", "ORG", world.org)
    b = Boq(Api(app, world, "est"))
    _priced(b)
    rev = b.api.post(f"{b.p}/revisions", {"label": "Rev 1"}).json()["revision"]
    viewer = Api(app, world, "viewer")
    seen = viewer.get(f"{b.p}/revisions/{rev['id']}").json()
    assert "net_total" not in seen and seen["gross_total"] == "1010.0000"
    assert "net_total" not in viewer.get(f"{b.p}/revisions").json()["items"][0]
    assert viewer.post(f"{b.p}/revisions", {"label": "x"}).status_code == 403
    assert viewer.post(f"{b.p}/recalculations", {}).status_code == 403
    other = Boq(b.api, "B-2")
    assert b.api.get(f"{other.p}/revisions/{rev['id']}").status_code == 404
    assert b.api.get(f"{b.p}/revisions/{rev['id']}/diff", against=str(uuid.uuid4())).status_code == 404
    assert b.api.get(f"{b.p}/jobs/{uuid.uuid4()}").status_code == 404


def test_recalculation_job_runs_on_the_worker(
    world: World, app: FastAPI, rt: Runtime, worker_engine: Engine
) -> None:
    estimator(world, "est", *ALL_EDIT)
    b = Boq(Api(app, world, "est"))
    bill, a, _ = _priced(b)
    r = b.api.post(f"{b.p}/recalculations", {"bill_ids": [bill["id"]], "reason": "RATES_CHANGED"})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "RECALC" and job["status"] == "QUEUED"
    assert r.headers["location"] == f"/v1/orgs/{world.org}/projects/{b.pid}/jobs/{job['id']}"
    again = b.api.post(f"{b.p}/recalculations", {})
    assert again.status_code == 202 and again.json()["id"] == job["id"]  # one queued job covers both
    assert b.api.post(f"{b.p}/recalculations", {"bill_ids": [a["id"]]}).status_code == 404  # not a bill

    # a cache that went stale outside a BOQ command (as after a library or rounding change)
    world.sql("UPDATE boq_nodes SET gross_total = 1, net_total = 1 WHERE id = :i", i=a["id"])
    worker = Runtime(make_sessions(worker_engine), rt.clock)
    assert jobs.run_due(worker, job_handlers(app.state.adapters)).get("DONE") == 1
    done = b.api.get(f"{b.p}/jobs/{job['id']}").json()
    assert done["status"] == "DONE" and done["finished_at"] and done["error"] is None
    assert b.node(a["id"])["gross_total"] == "1000.0000"
    with world.admin.connect() as conn:
        summary = conn.execute(
            text("SELECT summary FROM shasmi.change_events WHERE project_id = :p ORDER BY rev DESC LIMIT 1"),
            {"p": b.pid},
        ).scalar_one()
    assert summary.startswith("Recalculated")
    fresh = b.api.post(f"{b.p}/recalculations", {})
    assert fresh.json()["id"] != job["id"]  # the done job no longer absorbs requests


def test_locked_estimate_freezes_but_refuses_recalculation(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    _priced(b)
    world.sql("UPDATE projects SET locked_at = now() WHERE id = :p", p=b.pid)
    assert b.api.post(f"{b.p}/recalculations", {}).status_code == 409
    assert b.api.post(f"{b.p}/revisions", {"label": "Locked tender"}).status_code == 201


def test_export_job_names_its_file_for_the_requester_only(
    world: World, app: FastAPI, rt: Runtime, worker_engine: Engine
) -> None:
    estimator(world)
    world.user("other")
    world.role("VIEW", "project.read")
    world.grant("other", "VIEW", "ORG", world.org)
    b = Boq(Api(app, world, "est"))
    _priced(b)
    job = b.api.post(f"{b.p}/exports", {"report": "BOQ", "format": "XLSX"})
    assert job.status_code == 202, job.text
    jid = job.json()["id"]
    worker = Runtime(make_sessions(worker_engine), rt.clock)
    jobs.run_due(worker, job_handlers(app.state.adapters))
    done = b.api.get(f"{b.p}/jobs/{jid}").json()
    assert done["status"] == "DONE", done
    res = done["result"]
    assert res["download"] == f"/v1/orgs/{world.org}/projects/{b.pid}/jobs/{jid}/file"
    assert res["file_name"].endswith(".xlsx") and res["size_bytes"] > 0
    got = b.api.get(f"{b.p}/jobs/{jid}/file")
    assert got.status_code == 200 and len(got.content) == res["size_bytes"]
    assert Api(app, world, "other").get(f"{b.p}/jobs/{jid}").json()["result"] is None
