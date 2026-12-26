"""Track T10 on real Postgres: price codes reprice their items, crews give rates, hours and durations, the
print layout pages a priced bill with page totals, collections and a summary that reconcile, and the seams
(cost codes, library versions, price books) store and list."""

from __future__ import annotations

import io
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from openpyxl import load_workbook
from pypdf import PdfReader
from sqlalchemy import text

from shasmi.platform.uow import Runtime

from .api_kit import Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq
from .test_api_reports import _ask, _file, work

__all__ = ["work"]  # the worker fixture, shared with the report tests


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _put(api: Api, path: str, body: Any, version: int) -> Any:
    h = {"X-CSRF-Token": api.csrf, "Idempotency-Key": uuid.uuid4().hex, "If-Match": f'"{version}"'}
    return api.client.put(api.url(path), json=body, headers=h)


def _items(b: Boq, n: int, qty: str = "10") -> list[dict[str, Any]]:
    bill = b.bill("Earthworks", ref_code="1")
    return [b.child(bill["id"], qty=qty, unit="m3", ref_code=f"A{i}") for i in range(n)]


def _one(world: World, stmt: str, **params: object) -> Any:
    with world.admin.connect() as c:
        return c.execute(text(stmt), params).scalar_one()


def _changes(world: World, project: str) -> int:
    return int(_one(world, "SELECT count(*) FROM shasmi.change_events WHERE project_id = :p", p=project))


def test_price_code_reprices_every_item_on_it(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    i1, i2, i3 = _items(b, 3)
    b.price(i3, pricing_mode="PLUG", plug_rate="5", plug_category="M")
    r = b.api.post(
        f"{b.p}/price-codes", {"code": "EXC", "description": "Excavate", "unit": "m3", "rate": "12.5"}
    )
    assert r.status_code == 201, r.text
    pc = r.json()["price_code"]
    assert pc["item_count"] == 0 and r.headers["etag"] == '"1"'
    for item in (i1, i2):
        node = b.node(item["id"])
        put = _put(
            b.api, f"{b.p}/items/{item['id']}/price-code", {"price_code_id": pc["id"]}, node["version"]
        )
        assert put.status_code == 200, put.text
        assert put.json()["repriced_items"] == 1
    assert Decimal(b.node(i1["id"])["net_unit_rate"]) == Decimal("12.5")
    before = _changes(world, b.pid)
    up = b.api.patch(f"{b.p}/price-codes/{pc['id']}", {"rate": "14"}, 1)
    assert up.status_code == 200, up.text
    assert up.json()["repriced_items"] == 2 and up.json()["price_code"]["item_count"] == 2
    assert _changes(world, b.pid) == before + 1  # one logged change names both items
    last = "SELECT node_ids FROM shasmi.change_events WHERE project_id = :p ORDER BY rev DESC LIMIT 1"
    nodes = _one(world, last, p=b.pid)
    assert {str(n) for n in nodes} == {i1["id"], i2["id"]}
    for item in (i1, i2):
        assert Decimal(b.node(item["id"])["net_total"]) == Decimal("140")
    assert Decimal(b.node(i3["id"])["net_unit_rate"]) == Decimal("5")  # not on the code
    listed = b.api.get(f"{b.p}/price-codes").json()["items"]
    assert [(p["code"], p["item_count"]) for p in listed] == [("EXC", 2)]
    assert b.api.delete(f"{b.p}/price-codes/{pc['id']}", 2).status_code == 422  # still used
    dup = b.api.post(f"{b.p}/price-codes", {"code": "EXC", "description": "again", "rate": "1"})
    assert dup.status_code == 422
    for item in (i1, i2):  # off the code: the item's own pricing (unpriced here) comes back
        node = b.node(item["id"])
        off = _put(b.api, f"{b.p}/items/{item['id']}/price-code", {"price_code_id": None}, node["version"])
        assert off.status_code == 200, off.text
    assert Decimal(b.node(i1["id"])["net_total"]) == 0
    assert b.api.delete(f"{b.p}/price-codes/{pc['id']}", 2).status_code == 200


def _crew_project(b: Boq) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    def res(code: str, cat: str, unit: str, rate: str) -> dict[str, Any]:
        body = {"resource_code": code, "category": cat, "description": code, "unit": unit, "base_rate": rate}
        r = b.api.post(f"{b.p}/resources", body)
        assert r.status_code == 201, r.text
        return dict(r.json()["resource"])

    lab, exc = res("L100", "L", "hr", "15"), res("P200", "P", "hr", "120")
    day = res("L300", "L", "day", "200")
    crew = b.api.post(
        f"{b.p}/crews",
        {"code": "CR-EXC", "name": "Excavation crew", "output_qty": "12", "output_unit": "m3", "per": "HOUR",
         "members": [{"resource_id": lab["id"], "count": "3"}, {"resource_id": exc["id"], "count": "1"}]},
    )  # fmt: skip
    assert crew.status_code == 201, crew.text
    bad = b.api.post(
        f"{b.p}/crews",
        {"code": "CR-BAD", "name": "x", "output_qty": "1", "output_unit": "m3", "per": "HOUR",
         "members": [{"resource_id": day["id"], "count": "1"}]},
    )  # fmt: skip
    assert bad.status_code == 422  # a day-rated member in a crew per hour
    return crew.json(), lab, exc


def test_crew_build_up_gives_rate_hours_and_duration(world: World, app: FastAPI, work: Any) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    (item,) = _items(b, 1, qty="120")
    crew, lab, _ = _crew_project(b)
    item = b.price(item, pricing_mode="WORKSHEET").json()["node"]
    crew_res = b.api.get(f"{b.p}/resources", q="CR-EXC").json()["items"][0]
    ln = b.api.post(
        f"{b.p}/items/{item['id']}/worksheet/lines",
        {"line_type": "RESOURCE", "resource_id": crew_res["id"], "formula_expr": "1"},
    )
    assert ln.status_code == 201, ln.text
    assert Decimal(b.node(item["id"])["net_unit_rate"]) == Decimal("13.75")  # (3 x 15 + 120) / 12 m3 per hour
    h = b.api.get(f"{b.p}/hours").json()
    assert (Decimal(h["labour_hours"]), Decimal(h["plant_hours"])) == (Decimal(30), Decimal(10))
    assert Decimal(h["rows"][0]["duration_days"]) == Decimal("1.25")  # 10 crew hours / the 8-hour day
    world.sql("UPDATE org_settings SET working_day_hours = 10 WHERE org_id = :o", o=world.org)
    assert Decimal(b.api.get(f"{b.p}/hours").json()["rows"][0]["duration_days"]) == 1  # the company's day
    h8 = b.api.get(f"{b.p}/hours", hours_per_day="8").json()
    assert Decimal(h8["rows"][0]["duration_days"]) == Decimal("1.25")  # a day length asked for wins
    by_res = b.api.get(f"{b.p}/hours", by="RESOURCE").json()["rows"]
    assert {r["resource_id"]: Decimal(r["labour_hours"]) for r in by_res}[lab["id"]] == Decimal(30)
    up = b.api.patch(f"{b.p}/crews/{crew['id']}", {"output_qty": "15"}, crew["version"])
    assert up.status_code == 200, up.text
    assert Decimal(b.node(item["id"])["net_unit_rate"]) == Decimal(11)
    assert Decimal(b.api.get(f"{b.p}/hours").json()["labour_hours"]) == Decimal(24)
    direct = b.api.patch(f"{b.p}/resources/{crew_res['id']}", {"description": "x"}, crew_res["version"] + 1)
    assert direct.status_code == 422  # a crew's resource changes only through the crew
    listed = b.api.get(f"{b.p}/crews").json()["items"]
    assert listed[0]["code"] == "CR-EXC" and len(listed[0]["members"]) == 2
    job = _ask(b, "exports", {"report": "RESOURCE_SUMMARY", "format": "XLSX"})
    assert work().get("DONE") == 1
    rows = [[c.value for c in r] for r in load_workbook(io.BytesIO(_file(b, job).content)).active.iter_rows()]
    hours = {r[1]: r[3] for r in rows if r[1] in {"Labour hours", "Plant hours"}}
    assert {k: Decimal(str(v)) for k, v in hours.items()} == {"Labour hours": 24, "Plant hours": 8}


def test_paged_bill_reconciles_page_totals_collections_and_summary(
    world: World, app: FastAPI, work: Any
) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    bills = []
    for n in (1, 2):
        bill = b.bill(f"Bill {n}", ref_code=str(n))
        bills.append(bill)
        for i in range(5):
            item = b.child(bill["id"], qty=str(3 + i), unit="m2", ref_code=f"{n}.{i}")
            b.price(item, pricing_mode="PLUG", plug_rate=f"{7 + i}.13", plug_category="M")
    got = b.api.get(f"{b.p}/print-layout")
    assert got.status_code == 200 and got.headers["etag"] == '"1"' and got.json()["page_totals"] is False
    bad = _put(b.api, f"{b.p}/print-layout", {"collection_pages": True}, 1)
    assert bad.status_code == 422  # collections add up page totals
    layout = {"page_totals": True, "collection_pages": True, "summary_page": True, "rows_per_page": 10,
              "page_breaks": [b.api.get(f"{b.p}/boq").json()["items"][3]["id"]]}  # fmt: skip
    r = _put(b.api, f"{b.p}/print-layout", layout, 1)
    assert r.status_code == 200, r.text
    assert r.headers["etag"] == '"2"' and "_version" not in r.json()
    assert _put(b.api, f"{b.p}/print-layout", layout, 1).status_code == 412
    pdf_job = _ask(b, "prints", {"report": "PRICED_BOQ"})
    xlsx_job = _ask(b, "exports", {"report": "PRICED_BOQ", "format": "XLSX"})
    assert work().get("DONE") == 2  # both reconciled (a total that didn't add up fails the job)
    pages = PdfReader(io.BytesIO(_file(b, pdf_job).content)).pages
    text = "".join(p.extract_text() for p in pages)
    assert "Page 1 carried to collection" in text and "Collection: Bill 1" in text and "Summary" in text
    assert len(pages) >= 6  # bill 1 in two pages + collection, bill 2 + collection, summary
    rows = [
        [c.value for c in r] for r in load_workbook(io.BytesIO(_file(b, xlsx_job).content)).active.iter_rows()
    ]
    tender = Decimal(b.project()["gross_total"])
    assert Decimal(str(rows[-1][5])) == tender
    summary = [r for r in rows if r[1] in {"Bill 1", "Bill 2"} and r[5] is not None]
    assert sum(Decimal(str(r[5])) for r in summary) == tender
    for bill in bills:
        assert Decimal(str(next(r[5] for r in summary if r[1] == bill["description"]))) == Decimal(
            b.node(bill["id"])["gross_total"]
        )


def test_cost_code_library_version_and_price_book_seams(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    (item,) = _items(b, 1)
    world.user("lib")
    world.role("LIB", "costcode.manage", "library.read", "library.rate.approve", "boq.structure.edit")
    world.grant("lib", "LIB", "ORG", world.org)
    lib = Api(app, world, "lib", "aal2")
    cc = lib.post("/cost-codes", {"scheme": "ACTIVITY", "code": "01", "name": "Earthworks"})
    assert cc.status_code == 201, cc.text
    child = lib.post(
        "/cost-codes", {"scheme": "ACTIVITY", "code": "01.1", "name": "Dig", "parent_id": cc.json()["id"]}
    )
    assert child.status_code == 201, child.text
    assert (
        lib.post(
            "/cost-codes", {"scheme": "PHASE", "code": "x", "name": "x", "parent_id": cc.json()["id"]}
        ).status_code
        == 422
    )
    assert [c["code"] for c in lib.get("/cost-codes", scheme="ACTIVITY").json()["items"]] == ["01", "01.1"]
    links = {"links": [{"cost_code_id": child.json()["id"], "node_id": item["id"]}]}
    first = _put(lib, f"{b.p}/cost-code-links", links, 1)
    assert first.status_code == 200, first.text
    assert first.headers["etag"] == '"2"'
    assert _put(lib, f"{b.p}/cost-code-links", links, 2).headers["etag"] == '"3"'
    v = lib.post("/library/versions", {"label": "2027 Q1"})
    assert v.status_code == 201, v.text
    assert lib.post("/library/versions", {"label": "2027 Q1"}).status_code == 422
    book = lib.post("/library/price-books", {"name": "Abu Dhabi", "region": "AD", "currency": "AED",
                                             "library_version_id": v.json()["id"]})  # fmt: skip
    assert book.status_code == 201, book.text
    assert [x["label"] for x in lib.get("/library/versions").json()["items"]] == ["2027 Q1"]
    assert [x["name"] for x in lib.get("/library/price-books").json()["items"]] == ["Abu Dhabi"]
