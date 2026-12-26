"""Bid leveling over HTTP on real Postgres (Sprint 3 T2): the directory, a package with an alternate, three
quotes in two currencies levelled into one grid with plugs, soft award, then the CRITICAL award (second
factor, separation of duties) making a subcontract and pushing the rates into the BOQ; a split award by
line; a material package pushing a resource rate."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI

from shasmi.platform.uow import Runtime

from .api_kit import ALL_EDIT, Api, make_app
from .conftest import World

PROC = ("procurement.edit", "vendor.manage", "award.recommend", "finance.read")


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _people(world: World) -> None:
    world.user("est")
    world.role("EST", *ALL_EDIT, *PROC)
    world.grant("est", "EST", "ORG", world.org)
    world.user("boss")
    world.role("BOSS", "project.read", "award.approve", "cost.net.read", "finance.read")
    world.grant("boss", "BOSS", "ORG", world.org)


def _solo(world: World) -> None:
    """One person holding both halves of the pair through two roles (the DB keeps them in separate roles)."""
    world.user("solo")
    world.role("SOLO_EST", *ALL_EDIT, *PROC)
    world.role("SOLO_APPROVE", "award.approve")
    world.grant("solo", "SOLO_EST", "ORG", world.org)
    world.grant("solo", "SOLO_APPROVE", "ORG", world.org)


def _tender(api: Api, items: list[tuple[str, str, str, str]]) -> tuple[str, list[dict[str, Any]]]:
    r = api.post("/projects", {"code": "BL-1", "name": "Tower", "currency": "AED"})
    p = f"/projects/{r.json()['project']['id']}"
    bill = api.post(f"{p}/bills", {"description": "Bill 2"}).json()["node"]
    out = []
    for desc, unit, qty, rate in items:
        node = api.post(
            f"{p}/nodes/{bill['id']}/children",
            {"node_type": "ITEM", "description": desc, "unit": unit, "qty": qty},
        ).json()["node"]
        r = api.patch(
            f"{p}/items/{node['id']}/pricing", {"pricing_mode": "PLUG", "plug_rate": rate}, node["version"]
        )
        assert r.status_code == 200, r.text
        out.append(r.json()["node"])
    return p, out


def _vendor(api: Api, name: str, kind: str = "SUBCONTRACTOR") -> str:
    r = api.post("/vendors", {"name": name, "kind": kind, "trades": ["Concrete"]})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _cells(grid: dict[str, Any], quote: str) -> list[dict[str, Any]]:
    return [next(c for c in row["cells"] if c["quote_id"] == quote) for row in grid["rows"]]


def test_three_quotes_level_and_award_pushes_rates(app: FastAPI, world: World) -> None:
    _people(world)
    est = Api(app, world, "est")
    p, (exc, conc, rebar) = _tender(
        est,
        [("Excavate", "m3", "100", "20"), ("Concrete C40", "m3", "50", "300"), ("Rebar", "t", "10", "2500")],
    )
    va, vb, vc = _vendor(est, "Al Bina LLC"), _vendor(est, "Gulf Build"), _vendor(est, "Delta Contracting")
    assert est.post("/vendors", {"name": "  al bina llc ", "kind": "BOTH"}).status_code == 422  # same firm
    assert est.get("/vendors", trade="concrete").json()["items"][0]["name"] == "Al Bina LLC"

    r = est.post(
        f"{p}/packages", {"name": "Substructure", "category": "S", "item_ids": [exc["id"], conc["id"]]}
    )
    assert r.status_code == 201, r.text
    pkg = r.json()
    r = est.client.put(
        est.url(f"{p}/packages/{pkg['id']}/items"),
        json={"item_ids": [exc["id"], conc["id"], rebar["id"]]},
        headers=est._h(version=pkg["version"]),
    )
    assert r.status_code == 200 and r.json()["item_count"] == 3, r.text
    alt = est.post(f"{p}/packages/{pkg['id']}/alternates", {"code": "ALT-1", "description": "Precast"}).json()
    base = f"{p}/packages/{pkg['id']}"

    def quote(vendor: str, currency: str, lines: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
        r = est.post(f"{base}/quotes", {"vendor_id": vendor, "currency": currency, "lines": lines, **extra})
        assert r.status_code == 201, r.text
        return dict(r.json())

    qa = quote(
        va,
        "AED",
        [
            {"boq_item_id": exc["id"], "quoted_rate": "18", "scope_state": "INCLUDED"},
            {"boq_item_id": conc["id"], "quoted_rate": "310", "scope_state": "INCLUDED"},
            {"boq_item_id": rebar["id"], "quoted_rate": "2400", "scope_state": "INCLUDED"},
            {"alternate_id": alt["id"], "lump_sum_amount": "5000", "scope_state": "ALTERNATE"},
        ],
    )
    qb = quote(
        vb,
        "USD",
        [
            {"boq_item_id": exc["id"], "scope_state": "EXCLUDED"},
            {"boq_item_id": conc["id"], "quoted_rate": "80"},
            {"boq_item_id": rebar["id"], "quoted_rate": "700"},
            {"vendor_desc": "Mobilisation", "lump_sum_amount": "500"},
        ],
        fx_rate="3.6725",
        discount_pct="5",
    )
    qc = quote(
        vc,
        "AED",
        [
            {"boq_item_id": exc["id"], "quoted_rate": "25"},
            {"boq_item_id": conc["id"], "quoted_rate": "290"},
        ],
        qualifications=[{"kind": "EXCLUSION", "text": "Dewatering by others", "cost_impact": "1000"}],
    )
    assert len(qa["lines"]) == 4 and len(qc["lines"]) == 4  # rows left out become NOT_STATED lines
    assert any(ln["match_status"] == "UNMATCHED" for ln in qb["lines"])

    grid = est.get(f"{base}/leveling").json()
    assert [r.get("boq_item_id") or r.get("alternate_id") for r in grid["rows"]] == [
        exc["id"],
        conc["id"],
        rebar["id"],
        alt["id"],
    ]
    totals = {k: Decimal(v) for k, v in grid["totals"].items()}
    assert totals == {qa["id"]: Decimal("41300"), qb["id"]: Decimal("38377.60"), qc["id"]: Decimal("17000")}
    assert grid["missing"] == {qa["id"]: 0, qb["id"]: 1, qc["id"]: 1}
    assert Decimal(grid["qualification_totals"][qc["id"]]) == Decimal(1000)
    assert _cells(grid, qb["id"])[0]["flags"] == ["EXCLUDED"]

    def line_of(q: dict[str, Any], item: str) -> dict[str, Any]:
        full = est.get(f"{p}/quotes/{q['id']}").json()
        return dict(next(ln for ln in full["lines"] if ln.get("boq_item_id") == item))

    ln = line_of(qb, exc["id"])
    r = est.patch(f"{p}/quotes/{qb['id']}/lines/{ln['id']}", {"plug_source": "OWN_RATE"}, ln["version"])
    assert r.status_code == 200, r.text
    ln = line_of(qc, rebar["id"])
    body = {"plug_source": "OTHER_BIDDER", "plug_quote_id": qa["id"]}
    assert est.patch(f"{p}/quotes/{qc['id']}/lines/{ln['id']}", body, ln["version"]).status_code == 200
    grid = est.get(f"{base}/leveling").json()
    assert Decimal(grid["plug_totals"][qb["id"]]) == Decimal(2000)  # our 20.00 x 100, never in B's own total
    assert Decimal(grid["plug_totals"][qc["id"]]) == Decimal(24000)  # A's 2,400.00 x 10
    assert set(grid["missing"].values()) == {0}

    r = est.post(f"{base}/soft-award", {"quote_id": qb["id"], "alternate_ids": [alt["id"]]})
    assert r.status_code == 422  # B didn't price the alternate
    r = est.post(f"{base}/soft-award", {"quote_id": qa["id"], "alternate_ids": [alt["id"]], "note": "Lowest"})
    assert r.status_code == 200 and r.json()["kind"] == "SOFT", r.text
    assert est.get(base).json()["status"] == "SOFT_AWARDED"

    award = {"quote_id": qa["id"], "kind": "SUBCONTRACT", "commitment_ref": "SC-001"}
    assert est.post(f"{base}/award", award).status_code == 403  # no award.approve
    weak = Api(app, world, "boss")
    assert weak.post(f"{base}/award", award).json()["type"].endswith("authz/step-up")
    boss = Api(app, world, "boss", aal="aal2")
    assert boss.post(f"{base}/award", award | {"quote_id": qc["id"]}).status_code == 409  # not recommended
    r = boss.post(f"{base}/award", award)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["kind"], out["repriced_items"]) == ("FINAL", 3)
    node = est.get(f"{p}/nodes/{conc['id']}").json()
    assert (node["pricing_mode"], Decimal(node["plug_rate"]), node["plug_category"]) == (
        "PLUG",
        Decimal(310),
        "S",
    )
    sc = boss.get(f"{p}/commitments/{out['commitment_id']}").json()
    assert (sc["ref"], Decimal(sc["amount"]), sc["currency"]) == ("SC-001", Decimal(46300), "AED")  # + ALT-1
    assert [c["ref"] for c in boss.get(f"{p}/commitments").json()["items"]] == ["SC-001"]
    assert est.get(base).json()["status"] == "AWARDED"
    assert est.post(f"{base}/quotes", {"vendor_id": vc, "currency": "AED"}).status_code == 409


def test_split_award_by_line_and_separation_of_duties(app: FastAPI, world: World) -> None:
    _people(world)
    _solo(world)
    est, solo = Api(app, world, "est"), Api(app, world, "solo", aal="aal2")
    p, (exc, conc) = _tender(est, [("Excavate", "m3", "100", "20"), ("Concrete", "m3", "50", "300")])
    va, vb = _vendor(est, "Al Bina LLC"), _vendor(est, "Gulf Build")
    pkg = est.post(
        f"{p}/packages", {"name": "Sub", "category": "S", "item_ids": [exc["id"], conc["id"]]}
    ).json()
    base = f"{p}/packages/{pkg['id']}"
    qa = est.post(
        f"{base}/quotes",
        {
            "vendor_id": va,
            "currency": "AED",
            "lines": [
                {"boq_item_id": exc["id"], "quoted_rate": "18"},
                {"boq_item_id": conc["id"], "quoted_rate": "330"},
            ],
        },
    ).json()
    qb = est.post(
        f"{base}/quotes",
        {
            "vendor_id": vb,
            "currency": "AED",
            "lines": [
                {"boq_item_id": exc["id"], "quoted_rate": "21"},
                {"boq_item_id": conc["id"], "quoted_rate": "290"},
            ],
        },
    ).json()
    assert solo.post(f"{base}/soft-award", {"quote_id": qa["id"]}).status_code == 200
    award = {"quote_id": qa["id"], "kind": "SUBCONTRACT", "commitment_ref": "SC-1", "item_ids": [exc["id"]]}
    assert solo.post(f"{base}/award", award).status_code == 403  # STRICT: the recommender can't award
    world.sql("UPDATE org_settings SET sod_mode = 'SELF_APPROVE' WHERE org_id = :o", o=world.org)
    assert solo.post(f"{base}/award", award | {"self_approve": True}).status_code == 403  # needs a reason
    r = solo.post(f"{base}/award", award | {"self_approve": True, "reason": "only one approver today"})
    assert r.status_code == 200 and r.json()["repriced_items"] == 1, r.text
    assert est.get(base).json()["status"] == "LEVELING"  # concrete still open
    assert solo.post(f"{base}/soft-award", {"quote_id": qb["id"]}).status_code == 200
    second = {
        "quote_id": qb["id"],
        "kind": "SUBCONTRACT",
        "commitment_ref": "SC-2",
        "self_approve": True,
        "reason": "split award",
        "item_ids": [exc["id"]],
    }
    assert solo.post(f"{base}/award", second).status_code == 409  # excavation went to A
    r = solo.post(f"{base}/award", second | {"item_ids": []})
    assert r.status_code == 200, r.text
    assert est.get(base).json()["status"] == "AWARDED"
    refs = {c["ref"]: Decimal(c["amount"]) for c in est.get(f"{p}/commitments").json()["items"]}
    assert refs == {"SC-1": Decimal(1800), "SC-2": Decimal(14500)}


def test_material_quote_pushes_resource_rate(app: FastAPI, world: World) -> None:
    _people(world)
    _solo(world)
    world.sql("UPDATE org_settings SET sod_mode = 'SELF_APPROVE' WHERE org_id = :o", o=world.org)
    est, solo = Api(app, world, "est"), Api(app, world, "solo", aal="aal2")
    p, _ = _tender(est, [("Blockwork", "m2", "10", "60")])
    r = est.post(
        f"{p}/resources",
        {
            "resource_code": "M-BLK",
            "category": "M",
            "description": "Block 200",
            "unit": "nr",
            "base_rate": "4",
        },
    )
    assert r.status_code == 201, r.text
    res = r.json()["resource"]
    pkg = est.post(f"{p}/packages", {"name": "Blocks", "category": "M"}).json()
    r = est.client.put(
        est.url(f"{p}/packages/{pkg['id']}/items"),
        json={"resource_ids": [res["id"]]},
        headers=est._h(version=pkg["version"]),
    )
    assert r.status_code == 200, r.text
    base = f"{p}/packages/{pkg['id']}"
    supplier = _vendor(est, "Emirates Blocks", "SUPPLIER")
    q = est.post(
        f"{base}/quotes",
        {
            "vendor_id": supplier,
            "currency": "AED",
            "discount_pct": "10",
            "lines": [{"resource_id": res["id"], "quoted_rate": "3.50"}],
        },
    ).json()
    grid = est.get(f"{base}/leveling").json()
    assert grid["rows"][0]["resource_id"] == res["id"] and grid["rows"][0]["cells"][0]["rate"] == "3.15"
    assert solo.post(f"{base}/soft-award", {"quote_id": q["id"]}).status_code == 200
    award = {
        "quote_id": q["id"],
        "kind": "PURCHASE_ORDER",
        "commitment_ref": "PO-7",
        "self_approve": True,
        "reason": "sole supplier",
    }
    r = solo.post(f"{base}/award", award)
    assert r.status_code == 200, r.text
    rows = est.get(f"{p}/resources").json()["items"]
    assert Decimal(next(x for x in rows if x["id"] == res["id"])["base_rate"]) == Decimal("3.15")
