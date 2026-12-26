"""Import, export and print over HTTP on real Postgres, with the worker run in between: files reconcile
with the app's figures to the last decimal, redaction and requester-only downloads, the import round trip."""

from __future__ import annotations

import csv
import io
import uuid
import zipfile
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from openpyxl import Workbook, load_workbook
from pypdf import PdfReader
from sqlalchemy import Engine, text

from shasmi.modules.reports.jobs import handlers
from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.uow import Runtime
from shasmi.ports.fakes import FakeClock

from .api_kit import Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


@pytest.fixture
def work(app: FastAPI, worker_engine: Engine, clock: FakeClock) -> Any:
    worker = Runtime(make_sessions(worker_engine), clock)
    kinds = handlers(app.state.adapters)

    def drain() -> dict[str, int]:  # one pass runs one job per requester; run until none are left
        total: dict[str, int] = {}
        while counts := jobs.run_due(worker, kinds):
            for k, v in counts.items():
                total[k] = total.get(k, 0) + v
        return total

    return drain


def _job(world: World, job_id: str) -> Any:
    with world.admin.connect() as c:
        return c.execute(
            text("SELECT status, last_error FROM shasmi.jobs WHERE id = :i"), {"i": job_id}
        ).one()


def _ask(b: Boq, path: str, body: dict[str, Any], api: Api | None = None) -> str:
    r = (api or b.api).post(f"{b.p}/{path}", body)
    assert r.status_code == 202, r.text
    assert r.headers["location"].endswith(f"/jobs/{r.json()['id']}")
    return str(r.json()["id"])


def _file(b: Boq, job_id: str, api: Api | None = None) -> Any:
    return (api or b.api).get(f"{b.p}/jobs/{job_id}/file")


def _project(world: World, app: FastAPI) -> tuple[Boq, dict[str, Any]]:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    bill = b.bill("Substructure", ref_code="1")
    lvl = b.child(bill["id"], "LEVEL", description="Excavation", ref_code="1.1")
    i1 = b.child(lvl["id"], qty="10.5", unit="m3", description='=HYPERLINK("x") dig', ref_code="A")
    b.price(i1, pricing_mode="PLUG", plug_rate="12.345", plug_category="M")
    i2 = b.child(bill["id"], qty="3", description="Lump", ref_code="B")
    b.price(i2, pricing_mode="PLUG", lump_sum="100")
    b.child(bill["id"], "NOTE", description="Rates include <b>disposal</b>")
    cem = b.api.post(f"{b.p}/resources", {"resource_code": "M1002", "category": "M", "description": "Cement",
                                          "unit": "t", "base_rate": "300"}).json()["resource"]  # fmt: skip
    lab = b.api.post(f"{b.p}/resources", {"resource_code": "L1001", "category": "L", "description": "Labour",
                                          "unit": "hr", "base_rate": "15"}).json()["resource"]  # fmt: skip
    bill2 = b.bill("Concrete", ref_code="2")
    i3 = b.child(bill2["id"], qty="7.25", unit="m3", description="Slab", ref_code="C")
    i3 = b.price(i3, pricing_mode="WORKSHEET").json()["node"]
    ws = f"{b.p}/items/{i3['id']}/worksheet/lines"
    for res, f in ((cem, "0.35"), (lab, "2.5")):
        r = b.api.post(
            ws, {"line_type": "RESOURCE", "resource_id": res["id"], "formula_expr": f, "wastage_pct": "5"}
        )
        assert r.status_code == 201, r.text
    oh = b.api.post(
        f"{b.p}/markups", {"label": "Overheads", "kind": "PERCENT", "value": "7.5", "sort_order": 1}
    )
    assert oh.status_code == 201, oh.text
    return b, {"bills": [bill, bill2], "items": [i1, i2, i3]}


def _two(v: str) -> str:
    return str(Decimal(v).quantize(Decimal("0.01")))


def test_exports_and_prints_reconcile_with_the_app(world: World, app: FastAPI, work: Any) -> None:
    b, made = _project(world, app)
    gross = _two(b.project()["gross_total"])
    bills = [_two(b.node(x["id"])["gross_total"]) for x in made["bills"]]
    items = [_two(b.node(x["id"])["gross_total"]) for x in made["items"]]
    xlsx = _ask(b, "exports", {"report": "PRICED_BOQ", "format": "XLSX"})
    csv_job = _ask(b, "exports", {"report": "PRICED_BOQ", "format": "CSV"})
    normal = _ask(b, "prints", {"report": "PRICED_BOQ"})
    advanced = _ask(b, "prints", {"report": "PRICED_BOQ", "layout": "ADVANCED", "paper": "A3",
                                  "orientation": "LANDSCAPE"})  # fmt: skip
    res = _ask(b, "exports", {"report": "RESOURCE_SUMMARY", "format": "XLSX"})
    early = _file(b, xlsx)
    assert early.status_code == 409  # queued, not made yet
    assert work().get("DONE") == 5
    # xlsx: amounts are numbers with the app's figures; the formula-like text stays text
    got = _file(b, xlsx)
    assert got.status_code == 200 and got.headers["content-type"].startswith("application/vnd.openxml")
    assert got.headers["content-disposition"].startswith('attachment; filename="B-1-priced-boq.xlsx"')
    ws = load_workbook(io.BytesIO(got.content)).active
    rows = [[c.value for c in r] for r in ws.iter_rows(min_row=4)]
    amounts = [r[5] for r in rows]
    assert rows[-1][1] == "Total carried to tender summary" and _two(str(rows[-1][5])) == gross
    assert any(r[1] == '\'=HYPERLINK("x") dig' for r in rows)
    sheet = zipfile.ZipFile(io.BytesIO(got.content)).read("xl/worksheets/sheet1.xml").decode()
    for v in (*bills, *items, gross):  # the exact decimal text is in the file, not a float's
        assert f"<v>{v}</v>" in sheet, v
    totals = [r for r in rows if r[1] and str(r[1]).startswith("Total ") and r[0] is None]
    assert [_two(str(t[5])) for t in totals if t[1] in {"Total 1", "Total 2"}] == bills
    assert sum(
        Decimal(str(a)) for a, r in zip(amounts, rows, strict=True) if r[1] in {"Total 1", "Total 2"}
    ) == Decimal(gross)
    # CSV: same cells, text through safe_cell
    text_rows = list(csv.reader(io.StringIO(_file(b, csv_job).content.decode("utf-8-sig"))))
    assert text_rows[0] == ["Ref", "Description", "Unit", "Qty", "Rate", "Amount"]
    assert text_rows[-1][5] == gross and any(r[1].startswith("'=HYPERLINK") for r in text_rows)
    # PDF prints show the same figures; markup in a description prints as text
    pdf = "".join(p.extract_text() for p in PdfReader(io.BytesIO(_file(b, normal).content)).pages)
    for v in (*bills, gross):
        assert v in pdf
    assert "<b>disposal</b>" in pdf
    adv = "".join(p.extract_text() for p in PdfReader(io.BytesIO(_file(b, advanced).content)).pages)
    assert "M1002" in adv and "Cement" in adv and gross in adv
    # resource summary: qty x rate per resource, total is their sum
    rs = [
        [c.value for c in r]
        for r in load_workbook(io.BytesIO(_file(b, res).content)).active.iter_rows(min_row=4)
    ]
    total_at = next(i for i, r in enumerate(rs) if r[1] == "Total net resource cost")
    codes = [r[0] for r in rs[:total_at]]
    assert codes == ["L1001", "M1002"]
    assert Decimal(str(rs[total_at][5])) == sum(Decimal(str(r[5])) for r in rs[:total_at])
    # T10: then the hour totals of the build-ups (L1001 is labour in hours: 7.25 x 2.5 x 1.05)
    assert [(r[1], Decimal(str(r[3]))) for r in rs[total_at + 1 :]] == [("Labour hours", Decimal("19.03125"))]


def test_redaction_requester_only_and_stale_prices(world: World, app: FastAPI, work: Any) -> None:
    b, made = _project(world, app)
    world.user("viewer")
    world.role("VIEW", "project.read")
    world.grant("viewer", "VIEW", "ORG", world.org)
    viewer = Api(app, world, "viewer")
    denied = viewer.post(f"{b.p}/exports", {"report": "RESOURCE_SUMMARY", "format": "CSV"})
    assert denied.status_code == 403
    assert viewer.post(f"{b.p}/prints", {"report": "PRICED_BOQ", "layout": "ADVANCED"}).status_code == 403
    mine = _ask(b, "exports", {"report": "TENDER_SUMMARY", "format": "CSV"}, viewer)
    theirs = _ask(b, "exports", {"report": "TENDER_SUMMARY", "format": "CSV"})
    assert work().get("DONE") == 2
    head = _file(b, mine, viewer).content.decode("utf-8-sig").splitlines()[0]
    assert head == "Ref,Bill,Amount"  # no net cost or margin columns for a viewer
    full = _file(b, theirs).content.decode("utf-8-sig").splitlines()[0]
    assert full == "Ref,Bill,Amount,Net cost,Margin"
    assert _file(b, theirs, viewer).status_code == 404  # a file is its requester's
    bills = b.api.post(f"{b.p}/exports", {"report": "BOQ", "format": "CSV", "bill_ids": [str(uuid.uuid4())]})
    assert bills.status_code == 422
    item = made["items"][0]["id"]
    world.sql("UPDATE boq_nodes SET gross_total = gross_total + 1 WHERE id = :i", i=item)
    stale = _ask(b, "prints", {"report": "PRICED_BOQ"})
    assert work().get("FAILED") == 1
    assert _job(world, stale).last_error == "Prices are out of date"


def _bill_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Bill 3"
    for row in (
        ["Tower A, bill 3"],
        [],
        ["Item", "Description", "Unit", "Qty", "Rate", "Amount (AED)", "Remarks"],
        ["3.1", "Earthworks", None, None, None, None, None],
        ["a", "Excavate to 1.5 m", "m3", 120.5, 12.35, 1488.18, None],
        ["b", "Fill and compact", "m3", "1,200.25", "8.10", None, "imported fill"],
        ["c", "Bad qty", "m3", "lots", 2, None, None],
        [None, "Allow for dewatering", None, None, None, None, None],
        [None, "Total carried to collection", None, None, None, 11210.21, None],
    ):
        ws.append(row)
    hidden = wb.create_sheet("Hidden")
    hidden.sheet_state = "hidden"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _upload(b: Boq, data: bytes, name: str, key: str | None = None, api: Api | None = None) -> Any:
    a = api or b.api
    h = a._h(key) | {"Content-Type": "application/octet-stream"}
    return a.client.post(a.url(f"{b.p}/imports"), content=data, params={"file_name": name}, headers=h)


def test_import_upload_preview_apply(world: World, app: FastAPI, work: Any) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    data = _bill_xlsx()
    up = _upload(b, data, "tower-bill-3.xlsx", key="k1")
    assert up.status_code == 202, up.text
    imp = up.json()["import_id"]
    assert up.headers["location"].endswith(f"/jobs/{up.json()['job']['id']}")
    again = _upload(b, data, "tower-bill-3.xlsx", key="k1")
    assert again.json()["import_id"] == imp and again.headers.get("idempotent-replayed") == "true"
    reused = _upload(b, data + b"x", "tower-bill-3.xlsx", key="k1")  # same key, another file
    assert reused.status_code == 422 and reused.json()["type"].endswith("idempotency/key-reused")
    assert b.api.get(f"{b.p}/imports/{imp}").json()["status"] == "PARSING"
    assert work().get("DONE") == 1
    pre = b.api.get(f"{b.p}/imports/{imp}").json()
    assert pre["status"] == "READY" and [s["name"] for s in pre["sheets"]] == ["Bill 3"]
    assert pre["sheets"][0]["rows"] == 6
    fields = {m["column"]: m["field"] for m in pre["mapping"]}
    assert fields == {"Item": "REF", "Description": "DESCRIPTION", "Unit": "UNIT", "Qty": "QTY",
                      "Rate": "RATE", "Amount (AED)": "AMOUNT", "Remarks": "NOTE"}  # fmt: skip
    applied = b.api.post(f"{b.p}/imports/{imp}/apply", {"sheet": "Bill 3", "mapping": pre["mapping"]})
    assert applied.status_code == 202, applied.text
    assert work().get("DONE") == 1
    done = b.api.get(f"{b.p}/imports/{imp}").json()
    assert done["status"] == "APPLIED"
    messages = {(i["row"], i["message"].split(":")[0]) for i in done["issues"]}
    assert (7, "Not a number this field can hold, left out") in messages
    assert (9, "Total or summary row, not imported") in messages
    tree = b.api.get(f"{b.p}/boq").json()["items"]
    shape = [(n["node_type"], n["ref_code"], n["description"], n["qty"]) for n in tree]
    assert shape == [
        ("BILL", None, "Bill 3 (tower-bill-3.xlsx)", None),
        ("LEVEL", "3.1", "Earthworks", None),
        ("ITEM", "a", "Excavate to 1.5 m", "120.500000"),
        ("ITEM", "b", "Fill and compact", "1200.250000"),
        ("NOTE", None, "imported fill", None),
        ("ITEM", "c", "Bad qty", None),
        ("NOTE", None, "Allow for dewatering", None),
    ]
    assert tree[2]["gross_total"] == "1488.1800" and tree[3]["gross_total"] == "9722.0300"
    assert b.project()["gross_total"] == "11210.2100"
    twice = b.api.post(f"{b.p}/imports/{imp}/apply", {"sheet": "Bill 3", "mapping": pre["mapping"]})
    assert twice.status_code == 409


def test_import_csv_permissions_and_bad_files(world: World, app: FastAPI, work: Any) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    world.user("qs")
    world.role("STRUCT", "project.read", "boq.structure.edit")
    world.grant("qs", "STRUCT", "ORG", world.org)
    qs = Api(app, world, "qs")
    csv_data = b"Ref;Description;Unit;Qty;Rate\n1;Blockwork;m2;12,5;45,00\n"
    up = _upload(b, csv_data, "blocks.csv", api=qs)
    assert up.status_code == 202, up.text
    bad = _upload(b, b"PK\x03\x04 not really a zip", "x.xlsx", api=qs)
    assert bad.status_code == 202
    assert work() == {"DONE": 1, "FAILED": 1}
    failed = b.api.get(f"{b.p}/imports/{bad.json()['import_id']}").json()
    assert failed["status"] == "FAILED" and failed["issues"][0]["message"].startswith(
        "The file can't be read"
    )
    imp = up.json()["import_id"]
    mapping = b.api.get(f"{b.p}/imports/{imp}").json()["mapping"]
    no_rate_key = qs.post(f"{b.p}/imports/{imp}/apply", {"sheet": "CSV", "mapping": mapping})
    assert no_rate_key.status_code == 403  # quantities and rates need their own keys
    ok = b.api.post(f"{b.p}/imports/{imp}/apply", {"sheet": "CSV", "mapping": mapping})
    assert ok.status_code == 202 and work().get("DONE") == 1
    item = b.api.get(f"{b.p}/boq").json()["items"][1]
    assert (item["qty"], item["gross_unit_rate"], item["gross_total"]) == (
        "12.500000",
        "45.00000000",
        "562.5000",
    )
    world.user("viewer")
    world.role("VIEW", "project.read")
    world.grant("viewer", "VIEW", "ORG", world.org)
    assert _upload(b, csv_data, "blocks.csv", api=Api(app, world, "viewer")).status_code == 403
    assert _upload(b, b"", "empty.csv").status_code == 422
    plain = b.api._h() | {"Content-Type": "text/csv"}
    wrong = b.api.client.post(
        b.api.url(f"{b.p}/imports"), content=csv_data, params={"file_name": "a.csv"}, headers=plain
    )
    assert wrong.status_code == 422
