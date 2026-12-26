"""Sprint 2 S9 over HTTP on real Postgres: a new item is matched to build-ups of similar past items (same
unit, live build-up, projects where the caller reads net cost), the matches are stored once as rate-match
suggestions, and accepting one copies the build-up through the command bus."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI

from shasmi.ml.matching import MODEL_FLAG

from .api_kit import ALL_EDIT, Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq
from .test_api_ra_library import _library, _res


@pytest.fixture
def app(rt: Any) -> FastAPI:
    return make_app(rt)


def _item(b: Boq, desc: str, unit: str | None, res: dict[str, dict] | None = None) -> dict[str, Any]:
    kw: dict[str, Any] = {"description": desc, "qty": "10"} | ({"unit": unit} if unit else {})
    node = b.child(b.bill()["id"], **kw)
    if res is None:
        return node
    node = b.price(node, pricing_mode="WORKSHEET").json()["node"]
    ws = f"{b.p}/items/{node['id']}/worksheet/lines"
    for code, f in (("C-CONC", "1"), ("P3001", "0.5")):
        r = b.api.post(ws, {"line_type": "RESOURCE", "resource_id": res[code]["id"], "formula_expr": f})
        assert r.status_code == 201, r.text
    return node


def _match(b: Boq, node: dict[str, Any], api: Api | None = None) -> Any:
    return (api or b.api).post(f"{b.p}/items/{node['id']}/rate-matches")


def test_match_store_and_accept(world: World, app: FastAPI) -> None:
    estimator(world, "est", *ALL_EDIT, "suggestion.accept")
    api = Api(app, world, "est")
    past = Boq(api, "P-OLD")
    res = _library(api, past.p)
    good = _item(past, "Reinforced concrete grade C40 in columns", "m3", res)
    _item(past, "Reinforced concrete grade C40 in columns", "m2", res)  # other unit
    _item(past, "Reinforced concrete grade C40 in beams", "m3")  # no build-up
    _item(past, "Painting to walls", "m3", res)  # not similar

    new = Boq(api, "P-NEW")
    _res(api, new.p, "L1001", "L", base_rate="20")
    assert api.post(f"{new.p}/fx-rates", {"currency": "USD", "rate": "3.6725"}).status_code == 201
    target = _item(new, "Reinforced concrete C40 to columns", "M3")
    target = new.price(target, pricing_mode="WORKSHEET").json()["node"]  # copy fills a worksheet item
    _item(new, "Reinforced concrete grade C40 in columns", "m3", res=None)  # same project: never a match

    r = _match(new, target)
    assert r.status_code == 201, r.text
    found = r.json()["suggestions"]
    assert [s["proposal"]["payload"]["from_node_id"] for s in found] == [good["id"]]
    s = found[0]
    assert s["kind"] == "RATE_MATCH" and s["subject_id"] == target["id"]
    assert s["proposal"]["type"] == "ra.worksheet.copy" and s["proposal"]["payload"]["mode"] == "REPLACE"
    assert "0" < s["score"] <= "1" and "columns" in s["explanation"]
    assert s["model"] == "pg-trgm-fts-rrf-1"

    again = _match(new, target).json()["suggestions"]  # stored once
    assert [x["id"] for x in again] == [s["id"]]
    listed = api.get(f"{new.p}/suggestions", subject_id=target["id"]).json()["suggestions"]
    assert [x["id"] for x in listed] == [s["id"]]

    r = api.post(f"/suggestions/{s['id']}/accept")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ACCEPTED"
    assert r.json()["result"]["changes"]["items"][0]["net_unit_rate"] == "168.61000000"  # labour at 20 here
    assert len(api.get(f"{new.p}/items/{target['id']}/worksheet").json()["lines"]) == 2
    assert api.get(f"{new.p}/suggestions", subject_id=target["id"]).json()["suggestions"] == []
    assert api.post(f"/suggestions/{s['id']}/accept").status_code == 409


def test_only_projects_with_net_cost_access(world: World, app: FastAPI) -> None:
    estimator(world)
    api = Api(app, world, "est")
    past = Boq(api, "P-OLD")
    _item(past, "Blockwork 200 mm thick", "m2", _library(api, past.p))
    new = Boq(api, "P-NEW")
    target = _item(new, "Blockwork 200mm thick walls", "m2")

    # project-level estimator on the new project only: the old one is hidden, so no match
    world.user("pe")
    world.role("PE", *ALL_EDIT)
    world.grant("pe", "PE", "PROJECT", new.pid)
    pe = Api(app, world, "pe")
    r = _match(new, target, pe)
    assert r.status_code == 201, r.text
    assert r.json()["suggestions"] == []

    # sees the old project but can't read net cost there: still no match
    world.role("READ", "project.read")
    world.grant("pe", "READ", "PROJECT", past.pid)
    assert _match(new, target, pe).json()["suggestions"] == []

    # needs ra.edit on the item
    estimator(world, "viewer", "project.read", "cost.net.read")
    assert _match(new, target, Api(app, world, "viewer")).status_code == 403

    # the org-wide estimator gets it; a level is refused
    assert len(_match(new, target).json()["suggestions"]) == 1
    level = new.child(new.bill("Bill 2")["id"], "LEVEL")
    assert _match(new, level).status_code == 422


def test_model_rerank_stays_off_until_flagged(world: World, app: FastAPI) -> None:
    estimator(world)
    api = Api(app, world, "est")
    past = Boq(api, "P-OLD")
    res = _library(api, past.p)
    _item(past, "Excavation in soft soil", "m3", res)
    new = Boq(api, "P-NEW")
    target = _item(new, "Excavation in soft soil to footings", "m3")
    assert _match(new, target).json()["suggestions"][0]["model"] == "pg-trgm-fts-rrf-1"

    app.state.adapters.flags._on.add((MODEL_FLAG, world.org))
    other = _item(new, "Excavation in soft soil to trenches", "m3")
    assert _match(new, other).json()["suggestions"][0]["model"] == "pg-trgm-fts-rrf-1+rerank"


def _mode(b: Boq, node: dict[str, Any]) -> str:
    got = b.node(node["id"])
    return str(got.get("node", got)["pricing_mode"])


def _setup(world: World, app: FastAPI) -> tuple[Api, Boq]:
    estimator(world, "est", *ALL_EDIT, "suggestion.accept")
    api = Api(app, world, "est")
    past = Boq(api, "P-OLD")
    _item(past, "Reinforced concrete grade C40 in columns", "m3", _library(api, past.p))
    new = Boq(api, "P-NEW")
    _res(api, new.p, "L1001", "L", base_rate="20")
    assert api.post(f"{new.p}/fx-rates", {"currency": "USD", "rate": "3.6725"}).status_code == 201
    return api, new


def test_copy_lines_or_accept_rate(world: World, app: FastAPI) -> None:
    api, new = _setup(world, app)
    copy_only = _item(new, "Reinforced concrete C40 to columns", "m3")
    rate = _item(new, "Reinforced concrete C40 in columns, level 2", "m3")
    s1 = _match(new, copy_only).json()["suggestions"][0]
    s2 = _match(new, rate).json()["suggestions"][0]
    assert s1["proposal"]["options"] == {"accept_rate": {"price_by_worksheet": True}}

    # "Copy lines": the build-up is copied, the item's pricing stays as it is
    r = api.post(f"/suggestions/{s1['id']}/accept")
    assert r.status_code == 200, r.text
    assert len(r.json()["result"]["lines"]) == 2
    assert _mode(new, copy_only) == "UNPRICED"

    # unknown option: refused, still open
    assert api.post(f"/suggestions/{s2['id']}/accept", {"option": "nope"}).status_code == 422
    # "Accept rate" needs boq.rate.edit as well as ra.edit: refused and nothing changes
    world.user("ra")
    world.role("RAONLY", "project.read", "ra.edit", "cost.net.read", "suggestion.accept")
    world.grant("ra", "RAONLY", "ORG", world.org)
    ra = Api(app, world, "ra")
    assert ra.post(f"/suggestions/{s2['id']}/accept", {"option": "accept_rate"}).status_code == 403
    assert _mode(new, rate) == "UNPRICED"
    assert len(api.get(f"{new.p}/items/{rate['id']}/worksheet").json()["lines"]) == 0

    # "Accept rate": copied and priced by the build-up in one command
    r = api.post(f"/suggestions/{s2['id']}/accept", {"option": "accept_rate"})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["changes"]["items"][0]["net_unit_rate"] == "168.61000000"
    assert _mode(new, rate) == "WORKSHEET"
