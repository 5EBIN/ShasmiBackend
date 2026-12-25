"""Sprint 2 S2 over HTTP on real Postgres: the worksheet preview prices like saving and writes nothing;
copying build-ups within and across projects; the rate-analysis list; the company template copied by a
job, with a build-up priced from the library matching the engine's golden figures; library promotions
with four eyes, aal2, stale pins and rate history."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, text

from shasmi.modules.library.template import JOBS
from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.uow import Runtime

from .api_kit import ALL_EDIT, Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _res(api: Api, p: str, code: str, cat: str, **kw: object) -> dict:
    body = {"resource_code": code, "category": cat, "description": code, "unit": "u"} | kw
    r = api.post(f"{p}/resources", body)
    assert r.status_code == 201, r.text
    return r.json()["resource"]


def _library(api: Api, p: str) -> dict[str, dict]:
    """The golden recipe (test_api_library): cement 300, labour 15, pump 10 USD at 3.6725, concrete."""
    assert api.post(f"{p}/fx-rates", {"currency": "USD", "rate": "3.6725"}).status_code == 201
    out = {
        "M1002": _res(api, p, "M1002", "M", base_rate="300"),
        "L1001": _res(api, p, "L1001", "L", base_rate="15"),
        "P3001": _res(api, p, "P3001", "P", base_rate="10", currency="USD"),
        "C-CONC": _res(api, p, "C-CONC", "M", resource_kind="COMPLEX"),
    }
    url = f"{p}/resources/{out['C-CONC']['id']}/lines"
    body = {"child_resource_id": out["M1002"]["id"], "formula_expr": "0.35", "wastage_pct": "5"}
    assert api.post(url, body).status_code == 201
    assert api.post(url, {"child_resource_id": out["L1001"]["id"], "formula_expr": "2"}).status_code == 201
    return out


def _worksheet_item(b: Boq, res: dict[str, dict]) -> dict:
    item = b.price(b.child(b.bill()["id"], qty="10"), pricing_mode="WORKSHEET").json()["node"]
    ws = f"{b.p}/items/{item['id']}/worksheet/lines"
    for code, f in (("C-CONC", "1"), ("P3001", "0.5")):
        r = b.api.post(ws, {"line_type": "RESOURCE", "resource_id": res[code]["id"], "formula_expr": f})
        assert r.status_code == 201, r.text
    return item


def _master(api: Api) -> str:
    r = api.post("/projects", {"code": "LIB", "name": "Library", "currency": "AED", "kind": "MASTER"})
    assert r.status_code == 201, r.text
    return f"/projects/{r.json()['project']['id']}"


def test_simulate_list_and_copy(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"))
    res = _library(b.api, b.p)
    item = _worksheet_item(b, res)
    ws = f"{b.p}/items/{item['id']}/worksheet"
    before = b.node(item["id"])
    conc, pump = res["C-CONC"]["id"], res["P3001"]["id"]
    lines = [{"line_type": "VARIABLE", "var_name": "K", "formula_expr": "2"},
             {"line_type": "RESOURCE", "resource_id": conc, "formula_expr": "K * 0.5"},
             {"line_type": "RESOURCE", "resource_id": pump, "formula_expr": "1", "per": "2"}]  # fmt: skip
    r = b.api.post(f"{ws}/simulate", {"lines": lines})
    assert r.status_code == 200, r.text
    sim = r.json()
    assert sim["buildup_rate"] == "158.61000000" and sim["net_unit_rate"] == "158.61000000"
    assert [ln["coefficient"] for ln in sim["lines"]] == ["2.0000000000", "1.0000000000", "1.0000000000"]
    assert [ln["line_amount"] for ln in sim["lines"]][1:] == ["140.25000000", "18.36250000"]
    assert sim["gross_total"] == "1586.1000"
    assert b.node(item["id"]) == before  # nothing written
    bad = b.api.post(f"{ws}/simulate", {"lines": [{"line_type": "RESOURCE", "formula_expr": "1"}]})
    assert bad.status_code == 422
    # ra.edit without net-cost access can't preview
    estimator(world, "blind", "project.read", "ra.edit", "boq.rate.edit")
    assert Api(app, world, "blind").post(f"{ws}/simulate", {"lines": lines}).status_code == 403

    listed = b.api.get(f"{b.p}/rate-analyses").json()
    assert [(i["node_id"], i["line_count"], i["buildup_rate"]) for i in listed["items"]] == [
        (item["id"], 2, "158.61000000")
    ]

    # same project: append doubles the exact build-up (317.225 prints 317.23); replace brings it back
    other = b.price(b.child(b.bill("Bill 2")["id"], qty="1"), pricing_mode="WORKSHEET").json()["node"]
    url = f"{b.p}/items/{other['id']}/worksheet/copy"
    r = b.api.post(url, {"from_node_id": item["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["changes"]["items"][0]["net_unit_rate"] == "158.61000000"
    r = b.api.post(url, {"from_node_id": item["id"], "mode": "APPEND"})
    assert len(r.json()["lines"]) == 4 and r.json()["changes"]["items"][0]["net_unit_rate"] == "317.23000000"
    assert b.api.post(url, {"from_node_id": item["id"]}).json()["lines"].__len__() == 2
    assert b.api.post(url, {"from_node_id": other["id"]}).status_code == 422  # not from itself

    # another project: the resources it needs come along (by code; codes there are kept)
    c = Boq(b.api, "B-2")
    _res(b.api, c.p, "L1001", "L", base_rate="20")  # this project's own labour rate
    assert b.api.post(f"{c.p}/fx-rates", {"currency": "USD", "rate": "3.6725"}).status_code == 201
    target = c.price(c.child(c.bill()["id"], qty="1"), pricing_mode="WORKSHEET").json()["node"]
    r = b.api.post(
        f"{c.p}/items/{target['id']}/worksheet/copy", {"from_project_id": b.pid, "from_node_id": item["id"]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["changes"]["items"][0]["net_unit_rate"] == "168.61000000"  # 2 h labour at 20
    codes = sorted(x["resource_code"] for x in b.api.get(f"{c.p}/resources").json()["items"])
    assert codes == ["C-CONC", "L1001", "M1002", "P3001"]


def test_template_copy_prices_like_the_golden_tender(
    world: World, app: FastAPI, admin_engine: Engine, worker_engine: Engine, rt: Runtime
) -> None:
    estimator(world)
    api = Api(app, world, "est")
    lib = _master(api)
    _library(api, lib)
    m = api.post(f"{lib}/markups", {"label": "Profit", "kind": "PERCENT", "value": "10"})
    assert m.status_code == 201, m.text
    b = Boq(api)  # created after the markup: project.create already copied it
    r = api.post(f"{b.p}/template/apply", {})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "TEMPLATE_COPY" and job["status"] == "QUEUED"
    assert r.headers["Location"].endswith(f"{b.p}/jobs/{job['id']}")
    worker = Runtime(make_sessions(worker_engine), rt.clock)
    assert jobs.run_due(worker, JOBS).get("DONE") == 1
    got = {x["resource_code"]: x for x in api.get(f"{b.p}/resources").json()["items"]}
    assert sorted(got) == ["C-CONC", "L1001", "M1002", "P3001"]
    assert {x["rate_source"] for x in got.values()} == {"MASTER"}
    assert got["C-CONC"]["base_rate"] == "140.25000000"
    assert [f["currency"] for f in api.get(f"{b.p}/fx-rates").json()["rates"]] == ["USD"]
    item = _worksheet_item(b, got)
    priced = b.node(item["id"])
    assert priced["net_unit_rate"] == "158.61000000" and priced["net_total"] == "1586.1000"
    assert priced["gross_unit_rate"] == "174.47000000"  # profit 10 % (174.471), copied once
    with admin_engine.connect() as c:
        status = c.execute(text("SELECT status FROM shasmi.jobs WHERE id = :j"), {"j": job["id"]}).scalar()
    assert status == "DONE"
    # again with overwrite after the library moves: the copy follows, the rest is kept
    up = api.patch(f"{lib}/resources/{_by_code(api, lib)['M1002']['id']}", {"base_rate": "320"}, 1)
    assert up.status_code == 200, up.text
    assert api.post(f"{b.p}/template/apply", {"overwrite": True, "markups": False}).status_code == 202
    assert jobs.run_due(worker, JOBS).get("DONE") == 1
    assert b.node(item["id"])["net_unit_rate"] == "165.96000000"
    assert api.post(f"{lib}/template/apply", {}).status_code == 422  # the template itself


def _by_code(api: Api, p: str) -> dict[str, dict]:
    return {x["resource_code"]: x for x in api.get(f"{p}/resources").json()["items"]}


def test_promotions(world: World, app: FastAPI) -> None:
    estimator(world, "est", *ALL_EDIT, "library.rate.propose")
    world.role("APPROVE", "library.rate.approve")  # SoD: propose and approve can't share a role
    world.grant("est", "APPROVE", "ORG", world.org)
    estimator(world, "mgr", "project.read", "cost.net.read", "library.rate.approve")
    est = Api(app, world, "est", aal="aal2")
    lib = _master(est)
    lib_res = _by_code(est, lib) | {"L1001": _res(est, lib, "L1001", "L", base_rate="15")}
    b = Boq(est)
    cement = _res(est, b.p, "M1002", "M", base_rate="310")
    labour = _res(est, b.p, "L1001", "L", base_rate="18")
    conc = _res(est, b.p, "C-CONC", "M", resource_kind="COMPLEX")
    url = f"{b.p}/resources/{conc['id']}/lines"
    assert est.post(url, {"child_resource_id": cement["id"], "formula_expr": "0.35"}).status_code == 201
    assert est.post(url, {"child_resource_id": labour["id"], "formula_expr": "2"}).status_code == 201

    r = est.post("/library/promotions", {"project_id": b.pid, "resource_id": conc["id"], "reason": "new mix"})
    assert r.status_code == 201, r.text
    promo = r.json()["promotion"]
    assert promo["state"] == "SUBMITTED" and promo["proposed_rate"] == "144.50000000"
    assert promo["library_resource_id"] is None and promo["resource_code"] == "C-CONC"
    again = est.post("/library/promotions", {"project_id": b.pid, "resource_id": conc["id"]})
    assert again.status_code == 409
    purl = f"/library/promotions/{promo['id']}"
    assert est.post(purl + "/approve", {}).status_code == 403  # four eyes: the proposer
    mgr_low = Api(app, world, "mgr")
    assert mgr_low.post(purl + "/approve", {}).status_code == 403  # CRITICAL key: needs aal2
    mgr = Api(app, world, "mgr", aal="aal2")
    r = mgr.post(purl + "/approve", {})
    assert r.status_code == 200, r.text
    done = r.json()["promotion"]
    # the library brings the missing cement child; its own labour (15) prices the recipe
    assert done["state"] == "APPROVED" and done["library_rate"] == "138.50000000"
    library = _by_code(est, lib)
    assert sorted(library) == ["C-CONC", "L1001", "M1002"]
    assert library["L1001"]["base_rate"] == lib_res["L1001"]["base_rate"]

    # a simple rate replaces the library's and keeps the old one in rate history
    r = est.post("/library/promotions", {"project_id": b.pid, "resource_id": labour["id"]})
    lp = r.json()["promotion"]
    assert lp["library_rate"] == "15.00000000" and lp["proposed_rate"] == "18.00000000"
    assert mgr.post(f"/library/promotions/{lp['id']}/approve", {}).status_code == 200
    assert _by_code(est, lib)["L1001"]["base_rate"] == "18.00000000"
    hist = world_rows(world, "SELECT rate FROM rate_history WHERE resource_id = :r", r=library["L1001"]["id"])
    assert [str(x) for x in hist] == ["15.00000000"]

    # a change after the request makes it stale; approving it is refused
    r = est.post("/library/promotions", {"project_id": b.pid, "resource_id": cement["id"]})
    cp = r.json()["promotion"]
    assert (
        est.patch(f"{b.p}/resources/{cement['id']}", {"base_rate": "330"}, cement["version"]).status_code
        == 200
    )
    assert est.get(f"/library/promotions/{cp['id']}").json()["state"] == "STALE"
    assert mgr.post(f"/library/promotions/{cp['id']}/approve", {}).status_code == 409
    states = [p["state"] for p in est.get("/library/promotions").json()["items"]]
    assert states == ["STALE", "APPROVED", "APPROVED"]
    assert [p["id"] for p in est.get("/library/promotions", state="STALE").json()["items"]] == [cp["id"]]

    # reject with a reason; rates stay hidden from callers without net-cost access
    fresh = est.get(f"{b.p}/resources/{cement['id']}").json()["resource"]
    rp = est.post("/library/promotions", {"project_id": b.pid, "resource_id": fresh["id"]}).json()[
        "promotion"
    ]
    r = mgr.post(f"/library/promotions/{rp['id']}/reject", {"reason": "too high for this region"})
    assert r.status_code == 200 and r.json()["promotion"]["state"] == "REJECTED"
    estimator(world, "prop", "project.read", "library.rate.propose")
    blind = Api(app, world, "prop").get(f"/library/promotions/{rp['id']}").json()
    assert blind["proposed_rate"] is None and blind["library_rate"] is None and blind["state"] == "REJECTED"
    assert (
        Api(app, world, "prop")
        .post("/library/promotions", {"project_id": b.pid, "resource_id": fresh["id"]})
        .status_code
        == 403
    )  # proposing needs net-cost access to the source


def world_rows(world: World, stmt: str, **params: object) -> list[object]:
    with world.admin.begin() as c:
        c.execute(text("SET search_path = shasmi, extensions"))
        return [r[0] for r in c.execute(text(stmt), params).all()]


def test_library_read_for_project_scoped_estimators(
    world: World, app: FastAPI, worker_engine: Engine, rt: Runtime
) -> None:
    """Sebin, Dec 25: library.read, held on one project, lets an estimator read and copy the library;
    it doesn't let them change it, and without it the library stays hidden."""
    estimator(world)  # org-wide: builds the library
    lib = _master(Api(app, world, "est"))
    lib_res = _library(Api(app, world, "est"), lib)
    job = world.project("JOB-1")
    for name, extra in (("site", ("library.read",)), ("plain", ())):
        world.user(name)
        world.role(name.upper(), "project.read", "project.edit", "ra.edit", "cost.net.read", *extra)
        world.grant(name, name.upper(), "PROJECT", job)
    site, plain = Api(app, world, "site"), Api(app, world, "plain")
    listed = site.get("/library/resources").json()["items"]
    assert {r["resource_code"]: r["base_rate"] for r in listed}["M1002"] == "300.00000000"
    one = site.get(f"/library/resources/{lib_res['C-CONC']['id']}").json()
    assert [ln["child_code"] for ln in one["lines"]] == ["M1002", "L1001"]
    assert plain.get("/library/resources").status_code == 403
    # reading isn't editing: the MASTER project's own routes still need a grant there
    m = lib_res["M1002"]
    assert site.patch(f"{lib}/resources/{m['id']}", {"base_rate": "1"}, m["version"]).status_code in (
        403,
        404,
    )
    assert site.get(f"{lib}/resources").status_code in (403, 404)
    # the template copy reads the library through RLS as the requester
    worker = Runtime(make_sessions(worker_engine), rt.clock)
    assert site.post(f"/projects/{job}/template/apply", {}).status_code == 202
    assert jobs.run_due(worker, JOBS).get("DONE") == 1
    codes = sorted(r["resource_code"] for r in site.get(f"/projects/{job}/resources").json()["items"])
    assert codes == ["C-CONC", "L1001", "M1002", "P3001"]
    assert plain.post(f"/projects/{job}/template/apply", {}).status_code == 422  # no library they can read
