"""Takeoff on real Postgres (Sprint 3 T4): a drawing splits into sheets, a calibrated viewport measures an
area with a cutout, the measurement sets the linked BOQ quantity and a later change moves it again; a new
revision flags the measurements in changed regions and holds their item until they are confirmed; the
legend, exports, tool sets and the model seam."""

from __future__ import annotations

import csv
import io
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from reportlab.pdfgen import canvas
from sqlalchemy import Engine

from shasmi.modules.job_registry import job_handlers
from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.uow import Runtime
from shasmi.ports.fakes import FakeClock

from .api_kit import ALL_EDIT, Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


@pytest.fixture
def work(app: FastAPI, worker_engine: Engine, clock: FakeClock) -> Any:
    worker = Runtime(make_sessions(worker_engine), clock)
    kinds = job_handlers(app.state.adapters)

    def drain() -> dict[str, int]:
        total: dict[str, int] = {}
        while counts := jobs.run_due(worker, kinds):
            for k, v in counts.items():
                total[k] = total.get(k, 0) + v
        return total

    return drain


def _pdf(pages: int = 2, extra_line: bool = False) -> bytes:
    """A 1000 x 500 pt drawing (aspect 0.5) with a wall outline; extra_line adds a new wall."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(1000, 500))
    for _ in range(pages):
        c.setLineWidth(3)
        c.rect(100, 250, 500, 200)  # PDF y runs up: top-left (0.1, 0.1) to (0.6, 0.5) on the sheet
        if extra_line:
            c.line(800, 50, 950, 50)
        c.showPage()
    c.save()
    return buf.getvalue()


def _upload(api: Api, path: str, data: bytes, name: str) -> Any:
    h = api._h() | {"Content-Type": "application/octet-stream"}
    return api.client.post(api.url(path), content=data, params={"file_name": name}, headers=h)


def _pt(x: str, y: str) -> dict[str, str]:
    return {"x": x, "y": y}


RECT = [_pt("0.1", "0.1"), _pt("0.6", "0.1"), _pt("0.6", "0.5"), _pt("0.1", "0.5")]
HOLE = [_pt("0.2", "0.2"), _pt("0.3", "0.2"), _pt("0.3", "0.3"), _pt("0.2", "0.3")]


def _setup(world: World, app: FastAPI, work: Any) -> tuple[Boq, dict[str, Any], dict[str, Any]]:
    estimator(world, "est", *ALL_EDIT, "takeoff.edit", "takeoff.read")
    b = Boq(Api(app, world, "est"))
    bill = b.bill("Finishes", ref_code="1")
    item = b.child(bill["id"], qty="1", unit="m2", description="Floor screed", ref_code="A")
    up = _upload(b.api, f"{b.p}/drawings", _pdf(), "GF plan.pdf")
    assert up.status_code == 202, up.text
    assert up.json()["kind"] == "TAKEOFF_SPLIT" and up.headers["location"].endswith(up.json()["id"])
    assert not work().get("FAILED")
    sheets = b.api.get(f"{b.p}/sheets").json()["items"]
    assert [s["sheet_no"] for s in sheets] == ["GF plan-1", "GF plan-2"]
    assert sheets[0]["page_width"] == "1000.00000000" and sheets[0]["page_height"] == "500.00000000"
    pdf = b.api.get(f"{b.p}/sheets/{sheets[0]['id']}/file")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    return b, item, sheets[0]


def _calibrate(b: Boq, sheet: dict[str, Any], **how: Any) -> dict[str, Any]:
    vp = {"name": "Plan", "corners": [_pt("0", "0"), _pt("1", "1")], "unit": "m"} | how
    r = b.api.patch(f"{b.p}/sheets/{sheet['id']}", {"viewports": [vp]}, sheet["version"])
    assert r.status_code == 200, r.text
    assert r.headers["etag"] == f'"{r.json()["version"]}"'
    return dict(r.json())


def test_measure_apply_and_follow_changes(world: World, app: FastAPI, work: Any) -> None:
    b, item, sheet = _setup(world, app, work)
    # 10 m between x 0.1 and 0.6 on the sheet: 20 m per page width
    sheet = _calibrate(b, sheet, calibration={"a": _pt("0.1", "0.5"), "b": _pt("0.6", "0.5"), "length": "10"})
    assert sheet["viewports"][0]["scale"] == "20.00000000"
    m = b.api.post(
        f"{b.p}/sheets/{sheet['id']}/measurements",
        {"geometry": "AREA", "points": RECT, "cutouts": [HOLE], "boq_item_id": item["id"]},
    )
    assert m.status_code == 201, m.text
    # 10 m x (0.4 x 0.5 x 20 =) 4 m = 40 m2, less the 2 m x 1 m cutout
    assert (m.json()["qty"], m.json()["unit"]) == ("38.000000", "m2")
    count = b.api.post(
        f"{b.p}/sheets/{sheet['id']}/measurements",
        {"geometry": "COUNT", "points": RECT[:3], "label": "Columns"},
    )
    assert count.json()["qty"] == "3.000000" and count.json()["unit"] == "nr"
    legend = b.api.get(f"{b.p}/takeoff/legend").json()["rows"]
    assert {(r["label"], r["qty"], r["count"]) for r in legend} == {
        (None, "38.000000", 1),
        ("Columns", "3.000000", 1),
    }

    ap = b.api.post(f"{b.p}/measurements/apply", {"item_ids": [item["id"]]})
    assert ap.status_code == 200 and ap.json()["kind"] == "TAKEOFF_APPLY", ap.text
    work()
    node = b.node(item["id"])
    assert (node["qty"], node["qty_source"]) == ("38.000000", "TAKEOFF")

    # a later change in the measurement moves the BOQ quantity (no second apply needed)
    moved = b.api.patch(f"{b.p}/measurements/{m.json()['id']}", {"cutouts": []}, m.json()["version"])
    assert moved.status_code == 200 and moved.json()["qty"] == "40.000000", moved.text
    assert work().get("DONE") == 1
    assert b.node(item["id"])["qty"] == "40.000000"
    # a new drawing scale (1:200 on a 1000 pt sheet: 70.55555556 m per page width) re-measures and re-applies
    _calibrate(b, sheet | {"version": sheet["version"]}, ratio="200")
    work()
    got = b.api.get(f"{b.p}/measurements", sheet_id=sheet["id"]).json()["items"]
    area = next(x for x in got if x["geometry"] == "AREA")
    assert area["qty"] == "497.808642" and b.node(item["id"])["qty"] == "497.808642"
    stale = b.api.patch(f"{b.p}/measurements/{area['id']}", {"label": "x"}, area["version"] - 1)
    assert stale.status_code == 412
    gone = b.api.delete(f"{b.p}/measurements/{area['id']}", area["version"])
    assert gone.status_code == 200, gone.text
    assert all(r["boq_item_id"] is None for r in b.api.get(f"{b.p}/takeoff/legend").json()["rows"])


def test_revision_overlay_flags_and_holds(world: World, app: FastAPI, work: Any) -> None:
    b, item, sheet = _setup(world, app, work)
    sheet = _calibrate(b, sheet, scale="20")
    inside = b.api.post(
        f"{b.p}/sheets/{sheet['id']}/measurements",
        {"geometry": "AREA", "points": RECT, "boq_item_id": item["id"]},
    ).json()
    far = b.api.post(
        f"{b.p}/sheets/{sheet['id']}/measurements",
        {"geometry": "LINEAR", "points": [_pt("0.05", "0.05"), _pt("0.06", "0.05")], "label": "Kerb"},
    ).json()
    b.api.post(f"{b.p}/measurements/apply", {})
    work()
    assert b.node(item["id"])["qty"] == "40.000000"

    rev = _upload(b.api, f"{b.p}/sheets/{sheet['id']}/revisions", _pdf(1, extra_line=True), "GF plan B.pdf")
    assert rev.status_code == 202, rev.text
    assert work().get("DONE") == 1
    sheets = b.api.get(f"{b.p}/sheets").json()["items"]
    new = next(s for s in sheets if s["supersedes_id"] == sheet["id"])
    assert new["viewports"][0]["scale"] == "20.00000000" and new["measurement_count"] == 2
    cmp = b.api.get(f"{b.p}/sheets/{new['id']}/compare").json()
    assert cmp["added_regions"] and not cmp["removed_regions"]
    for region in cmp["added_regions"]:  # the new wall is bottom right (PDF y 50 is sheet y 0.9)
        assert all(float(p["x"]) > 0.7 and float(p["y"]) > 0.8 for p in region)
    assert len(cmp["rematched"]) == 2 and not cmp["unreviewed"]

    # a revision that redraws the measured area: its measurement waits for review and holds the item
    rev2 = _upload(b.api, f"{b.p}/sheets/{new['id']}/revisions", _pdf(1), "GF plan C.pdf")
    assert rev2.status_code == 202
    work()
    newest = next(s for s in b.api.get(f"{b.p}/sheets").json()["items"] if s["supersedes_id"] == new["id"])
    cmp2 = b.api.get(f"{b.p}/sheets/{newest['id']}/compare").json()
    assert cmp2["removed_regions"] and len(cmp2["rematched"]) == 2  # the wall removed is far from both
    again = _upload(b.api, f"{b.p}/sheets/{newest['id']}/revisions", _pdf(1, extra_line=True), "D.pdf")
    work()
    assert again.status_code == 202
    latest = next(s for s in b.api.get(f"{b.p}/sheets").json()["items"] if s["supersedes_id"] == newest["id"])
    flagged = b.api.get(f"{b.p}/measurements", sheet_id=latest["id"]).json()["items"]
    assert {m["review_state"] for m in flagged} == {"REMATCHED"}
    # on an old revision nothing more can be measured, and only the latest sheet counts in the legend
    old = b.api.post(f"{b.p}/sheets/{sheet['id']}/measurements", {"geometry": "COUNT", "points": RECT[:1]})
    assert old.status_code == 409
    legend = b.api.get(f"{b.p}/takeoff/legend").json()["rows"]
    assert sum(r["count"] for r in legend) == 2
    assert inside["id"] not in {m["id"] for m in flagged} and far["id"] not in {m["id"] for m in flagged}


def test_unreviewed_measurement_holds_its_item(world: World, app: FastAPI, work: Any) -> None:
    b, item, sheet = _setup(world, app, work)
    sheet = _calibrate(b, sheet, scale="20")
    # measured over the bottom-right corner, where the next revision adds a wall
    corner = [_pt("0.78", "0.85"), _pt("0.97", "0.85"), _pt("0.97", "0.95"), _pt("0.78", "0.95")]
    b.api.post(
        f"{b.p}/sheets/{sheet['id']}/measurements",
        {"geometry": "AREA", "points": corner, "boq_item_id": item["id"]},
    )
    b.api.post(f"{b.p}/measurements/apply", {})
    work()
    before = b.node(item["id"])["qty"]
    _upload(b.api, f"{b.p}/sheets/{sheet['id']}/revisions", _pdf(1, extra_line=True), "B.pdf")
    work()
    new = next(s for s in b.api.get(f"{b.p}/sheets").json()["items"] if s["supersedes_id"] == sheet["id"])
    assert new["unreviewed_count"] == 1
    m = b.api.get(f"{b.p}/measurements", review_state="UNREVIEWED").json()["items"][0]
    b.api.post(f"{b.p}/measurements/apply", {})
    work()
    assert b.node(item["id"])["qty"] == before  # held until someone looks
    ok = b.api.patch(f"{b.p}/measurements/{m['id']}", {"review_state": "CONFIRMED"}, m["version"])
    assert ok.status_code == 200 and ok.json()["review_state"] == "CONFIRMED"
    assert work().get("DONE") == 1  # the item already comes from takeoff: confirming re-applies it


def test_export_tool_sets_models_and_permissions(world: World, app: FastAPI, work: Any) -> None:
    b, item, sheet = _setup(world, app, work)
    sheet = _calibrate(b, sheet, scale="20")
    b.api.post(
        f"{b.p}/sheets/{sheet['id']}/measurements",
        {"geometry": "PERIMETER", "points": RECT, "label": '=HYPERLINK("x") skirting'},
    )
    b.api.post(
        f"{b.p}/sheets/{sheet['id']}/measurements",
        {"geometry": "AREA", "points": RECT, "boq_item_id": item["id"], "deduct": True},
    )
    ex = b.api.post(f"{b.p}/takeoff/exports?format=csv", None)
    assert ex.status_code == 202, ex.text
    work()
    polled = b.api.get(f"{b.p}/takeoff/jobs/{ex.json()['id']}").json()
    assert polled["status"] == "DONE" and polled["result"]["download"].endswith("/file")
    f = b.api.get(f"{b.p}/takeoff/exports/{ex.json()['id']}/file")
    assert f.status_code == 200 and f.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(f.content.decode("utf-8-sig"))))
    assert rows[0][:3] == ["Sheet", "Revision", "Page"]
    assert {(r[6], r[8], r[9]) for r in rows[1:]} == {
        ("PERIMETER", "28.000000", "m"),
        ("AREA", "-40.000000", "m2"),
    }
    assert all(not c.startswith("=") for r in rows for c in r)
    xl = b.api.post(f"{b.p}/takeoff/exports", None)
    work()
    assert b.api.get(f"{b.p}/takeoff/exports/{xl.json()['id']}/file").content[:2] == b"PK"

    t = b.api.get(f"{b.p}/takeoff/tool-sets")
    assert t.json() == {"sets": {}} and t.headers["etag"] == '"1"'
    sets = {
        "sets": {
            "Finishes": [
                {"name": "Screed", "geometry": "AREA", "colour": "#336699"},
                {"name": "Slab", "geometry": "VOLUME", "colour": "#aa0000", "depth": "0.2"},
            ]
        }
    }
    h = b.api._h(version=1)
    put = b.api.client.put(b.api.url(f"{b.p}/takeoff/tool-sets"), json=sets, headers=h)
    assert put.status_code == 200 and put.headers["etag"] == '"2"', put.text
    assert put.json()["sets"]["Finishes"][1]["depth"] == "0.2"
    stale = b.api.client.put(b.api.url(f"{b.p}/takeoff/tool-sets"), json=sets, headers=b.api._h(version=1))
    assert stale.status_code == 412

    mf = _upload(b.api, f"{b.p}/models", b"ISO-10303-21;", "tower.ifc")
    assert mf.status_code == 201 and mf.json()["status"] == "STORED" and mf.json()["kind"] == "IFC", mf.text
    assert [x["file_name"] for x in b.api.get(f"{b.p}/models").json()["items"]] == ["tower.ifc"]

    world.user("viewer")
    world.role("VIEW", "project.read", "takeoff.read")
    world.grant("viewer", "VIEW", "PROJECT", uuid.UUID(b.pid))
    v = Api(app, world, "viewer")
    assert v.get(f"{b.p}/takeoff/legend").status_code == 200
    world.user("reader")
    world.role("READ", "project.read")  # reads the project but holds no takeoff.read (0027)
    world.grant("reader", "READ", "PROJECT", uuid.UUID(b.pid))
    plain = Api(app, world, "reader")
    assert plain.get(f"{b.p}/takeoff/legend").status_code == 403
    assert plain.get(f"{b.p}/sheets").status_code == 403
    denied = v.post(f"{b.p}/sheets/{sheet['id']}/measurements", {"geometry": "COUNT", "points": RECT[:1]})
    assert denied.status_code == 403
    assert v.get(f"{b.p}/takeoff/exports/{xl.json()['id']}/file").status_code == 404  # requester only
    bad = _upload(b.api, f"{b.p}/drawings", b"not a pdf", "x.pdf")
    assert bad.status_code == 202
    work()
    assert len(b.api.get(f"{b.p}/sheets").json()["items"]) == 2
