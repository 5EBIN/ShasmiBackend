"""BOQ tree, pricing and markups over HTTP on real Postgres: caches match the engine, BILL grants,
quantity-only users, BOLA across projects, field redaction."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import FastAPI

from shasmi.platform.uow import Runtime

from .api_kit import Api, estimator, make_app
from .conftest import World


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


class Boq:
    """Helpers over one project's BOQ."""

    def __init__(self, api: Api, code: str = "B-1") -> None:
        self.api = api
        r = api.post("/projects", {"code": code, "name": "Tower", "currency": "AED"})
        assert r.status_code == 201, r.text
        self.pid = r.json()["project"]["id"]
        self.p = f"/projects/{self.pid}"

    def bill(self, desc: str = "Bill 1", **kw: Any) -> dict[str, Any]:
        r = self.api.post(f"{self.p}/bills", {"description": desc} | kw)
        assert r.status_code == 201, r.text
        return r.json()["node"]

    def child(self, parent: str, node_type: str = "ITEM", **kw: Any) -> dict[str, Any]:
        r = self.api.post(
            f"{self.p}/nodes/{parent}/children", {"node_type": node_type, "description": "x"} | kw
        )
        assert r.status_code == 201, r.text
        return r.json()["node"]

    def price(self, node: dict[str, Any], **kw: Any) -> Any:
        return self.api.patch(f"{self.p}/items/{node['id']}/pricing", kw, node["version"])

    def node(self, node_id: str) -> dict[str, Any]:
        return self.api.get(f"{self.p}/nodes/{node_id}").json()

    def project(self) -> dict[str, Any]:
        return self.api.get(self.p).json()


def test_plug_items_roll_up_to_bills_and_tender(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    bill = b.bill()
    lvl = b.child(bill["id"], "LEVEL")
    i1 = b.child(lvl["id"], qty="10", unit="m3")
    i2 = b.child(bill["id"], qty="3")
    r = b.price(i1, pricing_mode="PLUG", plug_rate="12.345", plug_category="M")
    assert r.status_code == 200, r.text
    ch = r.json()["changes"]
    assert ch["tender"] == {"gross_total": "123.5000", "net_total": "123.5000", "unpriced": 1}
    assert {n["id"] for n in ch["nodes"]} == {bill["id"], lvl["id"]}
    item = r.json()["node"]
    assert item["net_unit_rate"] == "12.35000000" and item["net_total"] == "123.5000"
    assert item["mlps_split"] == {"M": "12.34500000"} and item["version"] == i1["version"] + 1
    lump = b.price(i2, pricing_mode="PLUG", lump_sum="100")  # HK DEVB TC 41/2002: the rate stands
    got = lump.json()["changes"]["items"][0]
    assert got["net_unit_rate"] == "33.33000000" and got["net_total"] == "99.9900"
    assert got["lump_sum_variance"] == "-0.0100"
    assert "lump_sum" in got["flags"]
    assert b.node(bill["id"])["gross_total"] == "223.4900"
    assert b.project()["gross_total"] == "223.4900"
    tree = b.api.get(f"{b.p}/boq").json()["items"]
    assert [n["id"] for n in tree] == [bill["id"], lvl["id"], i1["id"], i2["id"]]


def test_markups_flat_and_compound(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    bill = b.bill()
    item = b.child(bill["id"], qty="1")
    b.price(item, pricing_mode="PLUG", plug_rate="100")
    oh = b.api.post(
        f"{b.p}/markups", {"label": "Overheads", "kind": "PERCENT", "value": "6", "sort_order": 1}
    )
    assert oh.status_code == 201, oh.text
    pr = b.api.post(f"{b.p}/markups", {"label": "Profit", "kind": "PERCENT", "value": "5", "sort_order": 2})
    assert (
        pr.json()["changes"]["items"][0]["gross_unit_rate"] == "111.00000000"
    )  # flat: 100 x (1 + .06 + .05)
    rule = pr.json()["rule"]
    comp = b.api.patch(f"{b.p}/markups/{rule['id']}", {"compound": True}, rule["version"])
    assert comp.status_code == 200 and comp.json()["changes"]["items"][0]["gross_unit_rate"] == "111.30000000"
    assert b.node(item["id"])["gross_total"] == "111.3000"
    listed = b.api.get(f"{b.p}/markups").json()["rules"]
    assert [r["label"] for r in listed] == ["Overheads", "Profit"]
    gone = b.api.delete(f"{b.p}/markups/{rule['id']}", rule["version"] + 1)
    assert gone.status_code == 200 and gone.json()["rule"] is None
    assert b.node(item["id"])["gross_unit_rate"] == "106.00000000"


def test_provisional_override_and_validation(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    bill = b.bill()
    pc = b.child(bill["id"])
    bad = b.price(pc, pricing_mode="PROVISIONAL", sum_kind="PS", sum_amount="1000", addition_pct="5")
    assert bad.status_code == 422  # a PS takes no addition (NRM2 2.9)
    ok = b.price(pc, pricing_mode="PROVISIONAL", sum_kind="PC", sum_amount="1000", addition_pct="10")
    assert ok.status_code == 200 and ok.json()["node"]["gross_total"] == "1100.0000"
    typed = b.child(bill["id"], qty="2")
    half = b.price(typed, rate_override="50")
    assert half.status_code == 422  # a typed rate needs its basis
    g = b.price(typed, pricing_mode="PLUG", plug_rate="40", rate_override="55", rate_override_basis="GROSS")
    item = g.json()["changes"]["items"]
    assert item[0]["gross_unit_rate"] == "55.00000000" and item[0]["net_unit_rate"] == "40.00000000"
    assert "override" in item[0]["flags"]
    plugs = {"L": "10", "M": "5"}
    split = b.price(
        g.json()["node"],
        pricing_mode="SPLIT_PLUG",
        split_plug=plugs,
        rate_override=None,
        rate_override_basis=None,
    )
    assert split.status_code == 200, split.text
    assert split.json()["node"]["split_plug"] == {"L": "10.00000000", "M": "5.00000000"}
    assert split.json()["node"]["net_total"] == "30.0000"
    assert b.price(pc, pricing_mode=None).status_code in (412, 422)


def test_move_and_remove(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    bill = b.bill()
    l1, l2 = b.child(bill["id"], "LEVEL"), b.child(bill["id"], "LEVEL")
    item = b.child(l1["id"], qty="1")
    b.price(item, pricing_mode="PLUG", plug_rate="7")
    mv = b.api.post(f"{b.p}/nodes/{item['id']}/move", {"parent_id": l2["id"]})
    assert mv.status_code == 200, mv.text
    totals = {n["id"]: n["gross_total"] for n in mv.json()["changes"]["nodes"]}
    assert totals == {l1["id"]: "0.0000", l2["id"]: "7.0000"}
    assert b.api.post(f"{b.p}/nodes/{l2['id']}/move", {"parent_id": item["id"]}).status_code == 422
    assert b.api.post(f"{b.p}/nodes/{l2['id']}/move", {"parent_id": None}).status_code == 422
    first = b.api.post(f"{b.p}/nodes/{l2['id']}/move", {"parent_id": bill["id"], "first": True})
    assert [n["id"] for n in b.api.get(f"{b.p}/boq").json()["items"]][1] == l2["id"], first.text
    l2v = b.node(l2["id"])
    rm = b.api.delete(f"{b.p}/nodes/{l2['id']}", l2v["version"])
    assert rm.status_code == 200 and rm.json()["node"] is None
    assert rm.json()["changes"]["tender"]["gross_total"] == "0.0000"
    assert b.api.get(f"{b.p}/nodes/{item['id']}").status_code == 404


def test_qty_only_user_and_redaction(world: World, app: FastAPI) -> None:
    estimator(world)
    estimator(world, "qs", "project.read", "boq.qty.edit")
    b = Boq(Api(app, world, "est"))
    qs = Api(app, world, "qs")
    bill = b.bill()
    item = b.child(bill["id"], qty="1")
    b.price(item, pricing_mode="PLUG", plug_rate="10")
    item = b.node(item["id"])
    up = qs.patch(f"{b.p}/items/{item['id']}/quantity", {"qty": "4"}, item["version"])
    assert up.status_code == 200, up.text
    seen = up.json()["node"]
    assert seen["gross_total"] == "40.0000"
    for hidden in ("net_total", "net_unit_rate", "plug_rate", "mlps_split"):
        assert hidden not in seen
    assert "net_total" not in up.json()["changes"]["items"][0]
    assert (
        qs.patch(f"{b.p}/items/{item['id']}/pricing", {"plug_rate": "1"}, seen["version"]).status_code == 403
    )
    assert qs.get(f"{b.p}/markups").status_code == 403
    listed = qs.get(f"{b.p}/boq").json()["items"]
    assert all("net_total" not in n and "plug_rate" not in n for n in listed) and listed[1]["gross_total"]
    assert "net_total" not in qs.get("/projects").json()["items"][0]
    assert qs.patch(f"{b.p}/items/{item['id']}/quantity", {"qty": "5"}, item["version"]).status_code == 412


def test_bill_grant_and_bola(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    other = Boq(b.api, "B-2")
    a_bill, b_bill = b.bill("A"), b.bill("B")
    a_item, b_item = b.child(a_bill["id"], qty="1"), b.child(b_bill["id"], qty="1")
    foreign = other.child(other.bill()["id"], qty="1")
    world.user("sub")
    world.role("BILLQS", "project.read", "boq.qty.edit")
    world.grant("sub", "BILLQS", "BILL", uuid.UUID(a_bill["id"]))
    sub = Api(app, world, "sub")
    ok = sub.patch(f"{b.p}/items/{a_item['id']}/quantity", {"qty": "2"}, a_item["version"])
    assert ok.status_code == 200, ok.text
    assert (
        sub.patch(f"{b.p}/items/{b_item['id']}/quantity", {"qty": "2"}, b_item["version"]).status_code == 403
    )
    # a node of another project through this project's path is not found, for reads and writes
    est = b.api
    assert est.get(f"{b.p}/nodes/{foreign['id']}").status_code == 404
    assert (
        est.patch(f"{b.p}/items/{foreign['id']}/quantity", {"qty": "9"}, foreign["version"]).status_code
        == 404
    )
    assert (
        est.patch(f"{b.p}/nodes/{foreign['id']}", {"description": "y"}, foreign["version"]).status_code == 404
    )
