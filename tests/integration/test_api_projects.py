"""Sessions and project routes over HTTP on real Postgres."""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI

from shasmi.platform.uow import Runtime

from .api_kit import Api, estimator, make_app
from .conftest import World


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _new(api: Api, code: str = "T-1", **kw: object) -> dict:
    r = api.post("/projects", {"code": code, "name": "Tower", "currency": "AED"} | kw)
    assert r.status_code == 201, r.text
    return r.json()


def test_session_round_trip(world: World, app: FastAPI) -> None:
    estimator(world)
    api = Api(app, world, "est")
    me = api.client.get("/v1/session")
    assert me.status_code == 200 and me.json()["user_id"] == str(world.users["est"])
    assert me.headers["cache-control"] == "no-store"
    no_csrf = api.client.post("/v1/session/sign-out", headers={"Idempotency-Key": "x"})
    assert no_csrf.status_code == 403
    out = api.client.post("/v1/session/sign-out", headers={"Idempotency-Key": "x", "X-CSRF-Token": api.csrf})
    assert out.status_code == 200
    assert api.client.get("/v1/session").status_code == 401


def test_create_copies_master_markups_and_lists(world: World, app: FastAPI) -> None:
    estimator(world)
    api = Api(app, world, "est")
    master = _new(api, "MASTER", kind="MASTER")["project"]
    r = api.post(f"/projects/{master['id']}/markups", {"label": "Overheads", "kind": "PERCENT", "value": "6"})
    if r.status_code == 404:  # markup routes come with the BOQ module
        world.sql(
            "INSERT INTO markup_rules (id, org_id, project_id, kind, value, label, sort_order, compound) "
            "VALUES (:i, :o, :p, 'PERCENT', 6, 'Overheads', 1, false)",
            i=uuid.uuid4(), o=world.org, p=uuid.UUID(master["id"]),
        )  # fmt: skip
    created = _new(api, "T-1", unit_decimals=3)
    assert created["copied_markups"] == 1
    p = created["project"]
    assert p["unit_decimals"] == 3 and p["gross_total"] == "0.0000" and p["net_total"] == "0.0000"
    listed = api.get("/projects", limit=1)
    assert listed.status_code == 200 and len(listed.json()["items"]) == 1 and listed.json()["next_cursor"]
    second = api.get("/projects", limit=1, cursor=listed.json()["next_cursor"])
    assert {listed.json()["items"][0]["id"], second.json()["items"][0]["id"]} == {master["id"], p["id"]}
    assert api.post("/projects", {"code": "T-1", "name": "Again", "currency": "AED"}).status_code == 422


def test_patch_needs_if_match_and_current_version(world: World, app: FastAPI) -> None:
    estimator(world)
    api = Api(app, world, "est")
    p = _new(api)["project"]
    url = f"/projects/{p['id']}"
    assert api.patch(url, {"name": "B"}, None).status_code == 428
    assert api.patch(url, {"name": "B"}, p["version"] + 5).status_code == 412
    ok = api.patch(url, {"name": "B", "client_name": "ACME"}, p["version"])
    assert ok.status_code == 200 and ok.json()["project"]["name"] == "B"
    assert ok.headers["etag"] == f'"{p["version"] + 1}"'
    assert api.patch(url, {"client_name": None}, p["version"] + 1).json()["project"]["client_name"] is None
    assert api.patch(url, {"name": None}, p["version"] + 2).status_code == 422  # required setting
    got = api.get(url)
    assert got.status_code == 200 and got.headers["etag"] == f'"{p["version"] + 2}"'


def test_idempotent_replay_and_key_reuse(world: World, app: FastAPI) -> None:
    estimator(world)
    api = Api(app, world, "est")
    body = {"code": "R-1", "name": "Replay", "currency": "AED"}
    first = api.post("/projects", body, key="k-1")
    again = api.post("/projects", body, key="k-1")
    assert first.status_code == again.status_code == 201
    assert again.headers["idempotent-replayed"] == "true" and again.json() == first.json()
    assert api.post("/projects", body | {"name": "Other"}, key="k-1").status_code == 422


def test_net_cost_hidden_and_other_org_hidden(world: World, app: FastAPI) -> None:
    estimator(world)
    estimator(world, "qs", "project.read")
    api, qs = Api(app, world, "est"), Api(app, world, "qs")
    p = _new(api)["project"]
    seen = qs.get(f"/projects/{p['id']}")
    assert seen.status_code == 200 and "net_total" not in seen.json() and seen.json()["gross_total"]
    assert qs.patch(f"/projects/{p['id']}", {"name": "x"}, p["version"]).status_code == 403
    assert qs.get(f"/projects/{uuid.uuid4()}").status_code == 404
    other = Api(app, world, "est")
    other.org = uuid.uuid4()
    assert other.get(f"/projects/{p['id']}").status_code == 403  # not a member of that org


def test_fx_rates(world: World, app: FastAPI) -> None:
    estimator(world)
    api = Api(app, world, "est")
    p = _new(api)["project"]
    base = f"/projects/{p['id']}/fx-rates"
    made = api.post(base, {"currency": "USD", "rate": "3.6725"})
    assert made.status_code == 201, made.text
    rate = made.json()["rate"]
    assert api.post(base, {"currency": "USD", "rate": "3.7"}).status_code == 422
    assert api.post(base, {"currency": "AED", "rate": "1"}).status_code == 422
    upd = api.patch(f"{base}/{rate['id']}", {"rate": "3.67"}, rate["version"])
    assert upd.status_code == 200 and upd.json()["rate"]["rate"] == "3.67000000"
    gone = api.delete(f"{base}/{rate['id']}", rate["version"] + 1)
    assert gone.status_code == 200
    assert api.get(base).json()["rates"] == []
    back = api.post(base, {"currency": "USD", "rate": "3.6"})
    assert back.status_code == 201 and back.json()["rate"]["id"] == rate["id"]  # revived


def test_archive_blocks_edits(world: World, app: FastAPI) -> None:
    estimator(world)
    api = Api(app, world, "est")
    p = _new(api)["project"]
    arch = api.post(f"/projects/{p['id']}/archive")
    assert arch.status_code == 200 and arch.json()["project"]["archived_at"]
    version = arch.json()["project"]["version"]
    assert api.patch(f"/projects/{p['id']}", {"name": "x"}, version).status_code == 409
    assert [i["id"] for i in api.get("/projects").json()["items"]] == []
    assert len(api.get("/projects", include_archived=True).json()["items"]) == 1


def test_me_orgs_resolves_single_subdomain_or_picker(app: FastAPI, world: World) -> None:
    world.user("solo")
    solo = Api(app, world, "solo")
    r = solo.client.get("/v1/me/orgs")
    assert r.status_code == 200, r.text
    assert r.json()["resolved_by"] == "single" and r.json()["resolved_org_id"] == str(world.org)
    second, slug = uuid.uuid4(), f"acme{uuid.uuid4().hex[:8]}"
    world.sql(
        "INSERT INTO orgs (id, name, tier, slug) VALUES (:i, 'Acme', 'SUBDOMAIN', :s)", i=second, s=slug
    )
    world.sql(
        "INSERT INTO org_memberships (org_id, user_id, org_role, status) VALUES (:o, :u, 'MEMBER', 'ACTIVE')",
        o=second, u=world.users["solo"],
    )  # fmt: skip
    picker = solo.client.get("/v1/me/orgs").json()
    assert len(picker["orgs"]) == 2 and picker["resolved_org_id"] is None
    sub = solo.client.get("/v1/me/orgs", headers={"Host": f"{slug}.shasmi.app"}).json()
    assert (sub["resolved_by"], sub["resolved_org_id"]) == ("subdomain", str(second))
    stranger = solo.client.get("/v1/me/orgs", headers={"Host": "other.shasmi.app"}).json()
    assert stranger["resolved_org_id"] is None
    solo.client.cookies.clear()
    assert solo.client.get("/v1/me/orgs").status_code == 401
