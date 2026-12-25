"""Resources, recipes and worksheets over HTTP on real Postgres: rates ripple through recipes and FX into
item rates; cycles, unknown resources and missing FX are 422; build-ups need net-cost access."""

from __future__ import annotations

import pytest
from fastapi import FastAPI

from shasmi.platform.uow import Runtime

from .api_kit import Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _res(b: Boq, code: str, cat: str, **kw: object) -> dict:
    r = b.api.post(
        f"{b.p}/resources", {"resource_code": code, "category": cat, "description": code, "unit": "u"} | kw
    )
    assert r.status_code == 201, r.text
    return r.json()["resource"]


def test_recipe_worksheet_fx_and_ripple(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    cement = _res(b, "M1002", "M", base_rate="300")
    labour = _res(b, "L1001", "L", base_rate="15")
    no_fx = b.api.post(f"{b.p}/resources", {"resource_code": "P3001", "category": "P", "description": "pump",
                                            "unit": "hr", "base_rate": "10", "currency": "USD"})  # fmt: skip
    assert no_fx.status_code == 422  # a USD rate needs the project's USD exchange rate
    usd = b.api.post(f"{b.p}/fx-rates", {"currency": "USD", "rate": "3.6725"}).json()["rate"]
    pump = _res(b, "P3001", "P", base_rate="10", currency="USD")
    conc = _res(b, "C-CONC", "M", resource_kind="COMPLEX")
    url = f"{b.p}/resources/{conc['id']}/lines"
    r = b.api.post(url, {"child_resource_id": cement["id"], "formula_expr": "0.35", "wastage_pct": "5"})
    assert r.status_code == 201, r.text
    r = b.api.post(url, {"child_resource_id": labour["id"], "formula_expr": "2"})
    assert r.json()["resource"]["base_rate"] == "140.25000000" and [
        ln["coefficient"] for ln in r.json()["lines"]
    ] == [
        "0.3500000000",
        "2.0000000000",
    ]
    bill = b.bill()
    item = b.child(bill["id"], qty="10")
    item = b.price(item, pricing_mode="WORKSHEET").json()["node"]
    ws = f"{b.p}/items/{item['id']}/worksheet/lines"
    assert (
        b.api.post(ws, {"line_type": "RESOURCE", "resource_id": conc["id"], "formula_expr": "1"}).status_code
        == 201
    )
    ok = b.api.post(ws, {"line_type": "RESOURCE", "resource_id": pump["id"], "formula_expr": "0.5"})
    assert ok.status_code == 201, ok.text
    priced = ok.json()["changes"]["items"][0]
    assert priced["net_unit_rate"] == "158.61000000" and priced["net_total"] == "1586.1000"
    assert [ln["line_amount"] for ln in ok.json()["lines"]] == ["140.25000000", "18.36250000"]
    # cement up: the recipe and the item move in the same command
    up = b.api.patch(f"{b.p}/resources/{cement['id']}", {"base_rate": "320"}, cement["version"])
    assert up.status_code == 200, up.text
    assert up.json()["changes"]["items"][0]["net_unit_rate"] == "165.96000000"
    assert b.api.get(f"{b.p}/resources/{conc['id']}").json()["resource"]["base_rate"] == "147.60000000"
    assert (
        b.api.delete(f"{b.p}/fx-rates/{usd['id']}", usd["version"]).status_code == 422
    )  # the pump still needs it


def test_cycles_in_use_and_bad_formula(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    a = _res(b, "A", "M", resource_kind="COMPLEX")
    c = _res(b, "C", "M", resource_kind="COMPLEX")
    leaf = _res(b, "LEAF", "M", base_rate="1")
    assert (
        b.api.post(
            f"{b.p}/resources/{a['id']}/lines", {"child_resource_id": c["id"], "formula_expr": "1"}
        ).status_code
        == 201
    )
    loop = b.api.post(f"{b.p}/resources/{c['id']}/lines", {"child_resource_id": a["id"], "formula_expr": "1"})
    assert loop.status_code == 422
    bad = b.api.post(
        f"{b.p}/resources/{c['id']}/lines", {"child_resource_id": leaf["id"], "formula_expr": "2 +"}
    )
    assert bad.status_code == 422
    assert b.api.delete(f"{b.p}/resources/{c['id']}", c["version"]).status_code == 422  # A uses it
    simple_line = b.api.post(
        f"{b.p}/resources/{leaf['id']}/lines", {"child_resource_id": a["id"], "formula_expr": "1"}
    )
    assert simple_line.status_code == 422
    assert (
        b.api.post(
            f"{b.p}/resources", {"resource_code": "A", "category": "M", "description": "d", "unit": "u"}
        ).status_code
        == 422
    )
    listed = b.api.get(f"{b.p}/resources", q="lea").json()["items"]
    assert [r["resource_code"] for r in listed] == ["LEAF"]


def test_worksheet_variables_and_access(world: World, app: FastAPI) -> None:
    estimator(world)
    estimator(world, "qs", "project.read", "boq.qty.edit")
    b = Boq(Api(app, world, "est"))
    form = _res(b, "FORM", "M", base_rate="250")
    item = b.child(b.bill()["id"], qty="1")
    b.price(item, pricing_mode="WORKSHEET")
    ws = f"{b.p}/items/{item['id']}/worksheet"
    assert (
        b.api.post(
            ws + "/lines", {"line_type": "VARIABLE", "var_name": "THK", "formula_expr": "0.2"}
        ).status_code
        == 201
    )
    line = b.api.post(
        ws + "/lines",
        {"line_type": "RESOURCE", "resource_id": form["id"], "formula_expr": "THK * 10", "per": "100"},
    )
    assert line.status_code == 201, line.text
    assert line.json()["changes"]["items"][0]["net_unit_rate"] == "5.00000000"  # 250 x 2 / 100
    lid, ver = line.json()["line"]["id"], line.json()["line"]["version"]
    unknown = b.api.patch(f"{ws}/lines/{lid}", {"formula_expr": "NOPE * 2"}, ver)
    assert unknown.status_code == 422
    assert (
        b.api.patch(f"{ws}/lines/{lid}", {"per": "50"}, ver).json()["changes"]["items"][0]["net_unit_rate"]
        == "10.00000000"
    )
    qs = Api(app, world, "qs")
    assert qs.get(ws).status_code == 403
    assert "base_rate" not in qs.get(f"{b.p}/resources").json()["items"][0]
    assert len(b.api.get(ws).json()["lines"]) == 2
    gone = b.api.delete(f"{ws}/lines/{lid}", ver + 1)
    assert gone.status_code == 200 and gone.json()["line"] is None and len(gone.json()["lines"]) == 1
