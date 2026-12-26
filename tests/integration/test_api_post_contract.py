"""Contract after award over HTTP on real Postgres (Sprint 3 T3): a tender revision frozen as the contract
on the FIDIC 2017 preset, a variation priced from cost plus profit and approved (CRITICAL), and a golden
three-month contract whose IPCs certify (separation of duties, second factor) and reconcile to the last
decimal; a certified IPC is locked; claims get their 28 and 84 day deadlines; company defaults."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy import text

from shasmi.modules.job_registry import job_handlers
from shasmi.platform import jobs
from shasmi.platform.db.engine import make_sessions
from shasmi.platform.uow import Runtime

from .api_kit import ALL_EDIT, Api, make_app
from .conftest import World

QS = (
    "project.read",
    "finance.read",
    "contract.edit",
    "variation.raise",
    "measurement.record",
    "ipc.prepare",
    "claim.manage",
)
CERT = ("project.read", "finance.read", "contract.lock", "variation.approve", "ipc.certify")


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _people(world: World) -> None:
    for name, role, perms in (
        ("est", "EST", ALL_EDIT),
        ("qs", "QS", QS),
        ("eng", "CERT", CERT),
        ("boss", "BOSS", ("org.policies.manage",)),
    ):
        world.user(name)
        world.role(role, *perms)
        world.grant(name, role, "ORG", world.org)


def _tender(api: Api) -> tuple[str, dict[str, str], str]:
    made = api.post("/projects", {"code": "IPC-1", "name": "Tower", "currency": "AED"}).json()
    p = f"/projects/{made['project']['id']}"
    bill = api.post(f"{p}/bills", {"description": "Bill 2"}).json()["node"]
    ids = {}
    for desc, unit, qty, rate in (
        ("Excavate", "m3", "1000", "20"),
        ("Concrete", "m3", "500", "300"),
        ("Rebar", "t", "100", "2500"),
    ):
        node = api.post(
            f"{p}/nodes/{bill['id']}/children",
            {"node_type": "ITEM", "description": desc, "unit": unit, "qty": qty},
        ).json()["node"]
        r = api.patch(
            f"{p}/items/{node['id']}/pricing", {"pricing_mode": "PLUG", "plug_rate": rate}, node["version"]
        )
        assert r.status_code == 200, r.text
        ids[desc] = node["id"]
    r = api.post(f"{p}/revisions", {"label": "Tender"})
    assert r.status_code == 201, r.text
    return p, ids, r.json()["revision"]["id"]


def _num(d: dict[str, Any]) -> dict[str, Any]:
    """Decimal strings compared as numbers (the API sends them at the column's scale)."""
    return {
        k: Decimal(v) if isinstance(v, str) and v.replace(".", "").replace("-", "").isdigit() else v
        for k, v in d.items()
    }


def _t(totals: dict[str, Any], *keys: str) -> tuple[Decimal, ...]:
    return tuple(Decimal(totals[k]) for k in keys)


def _put(api: Api, path: str, body: Any, version: int) -> Any:
    return api.client.put(api.url(path), json=body, headers=api._h(version=version))


def _ipc(qs: Api, eng: Api, p: str, cutoff: str, lines: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    r = qs.post(f"{p}/ipcs", {"cutoff_date": cutoff})
    assert r.status_code == 201, r.text
    ipc = r.json()["ipc"]
    r = _put(qs, f"{p}/ipcs/{ipc['id']}/valuations", {"lines": lines}, ipc["version"])
    assert r.status_code == 200, r.text
    ipc = r.json()["ipc"]
    if "materials" in extra:
        r = _put(qs, f"{p}/ipcs/{ipc['id']}/materials", {"items": extra["materials"]}, ipc["version"])
        assert r.status_code == 200, r.text
    assert qs.post(f"{p}/ipcs/{ipc['id']}/submit").status_code == 200
    mine = qs.post(f"{p}/ipcs/{ipc['id']}/certify", {})
    assert mine.status_code in (403, 409), mine.text  # the preparer never certifies (no key, and not theirs)
    r = eng.post(f"{p}/ipcs/{ipc['id']}/certify", {})
    assert r.status_code == 200, r.text
    return dict(r.json()["ipc"])


def test_golden_contract_certifies_and_reconciles(app: FastAPI, world: World) -> None:
    _people(world)
    est, qs = Api(app, world, "est"), Api(app, world, "qs")
    eng = Api(app, world, "eng", aal="aal2")
    p, item, rev = _tender(est)

    freeze = {
        "revision_id": rev,
        "contract_sum": "420000",
        "advance_amount": "42000",
        "vat_pct": "5",
        "rules": {"retention_cap_pct": "5"},
    }
    assert (
        Api(app, world, "eng").post(f"{p}/contract/freeze", freeze).json()["type"].endswith("authz/step-up")
    )
    r = eng.post(f"{p}/contract/freeze", freeze)
    assert r.status_code == 201, r.text
    contract = r.json()["contract"]
    assert _num(contract["rules"]) == _num(
        {
            "retention_pct": "10",
            "retention_cap_pct": "5",
            "retention_release_at_taking_over_pct": "50",
            "advance_recovery_pct": "25",
            "advance_recovery_start_pct": "10",
            "payment_days": 56,
            "min_ipc_amount": None,
            "variation_profit_pct": "5",
            "indexation_enabled": False,
            "claim_notice_days": 28,
            "claim_full_days": 84,
        }
    )
    assert eng.post(f"{p}/contract/freeze", freeze).status_code == 409

    r = qs.post(
        f"{p}/variations",
        {
            "vo_no": "VO-1",
            "title": "Extra drain",
            "origin": "INSTRUCTION",
            "claimed_amount": "1000",
            "rate_basis": "INTERNAL",
        },
    )
    assert r.status_code == 201, r.text
    vo = r.json()["variation"]
    assert vo["status"] == "NOTIFIED"
    assert (
        qs.post(f"{p}/variations", {"vo_no": "VO-1", "title": "Again", "origin": "PROPOSAL"}).status_code
        == 422
    )
    r = eng.post(f"{p}/variations/{vo['id']}/approve", {})
    assert r.status_code == 200, r.text
    assert _t(r.json()["variation"], "approved_amount", "profit_pct") == (Decimal(1050), Decimal(5))
    assert qs.patch(f"{p}/variations/{vo['id']}", {"title": "Late"}, 2).status_code == 409

    m1 = _ipc(
        qs,
        eng,
        p,
        "2027-01-31",
        [
            {"boq_item_id": item["Excavate"], "basis": "QTY", "internal_qty": "1000", "external_qty": "800"},
            {"boq_item_id": item["Concrete"], "basis": "PERCENT", "pct_complete": "10"},
        ],
    )
    t1 = m1["totals"]
    assert (t1["measured_work"], t1["retention"], t1["advance_recovered"]) == ("31000.00", "-3100.00", "0.00")
    assert (t1["net_this_period"], t1["vat"], t1["due_this_period"]) == ("27900.00", "1395.00", "29295.00")
    assert m1["status"] == "CERTIFIED" and m1["due_date"] is not None
    locked = _put(qs, f"{p}/ipcs/{m1['id']}/valuations", {"lines": []}, m1["version"])
    assert locked.status_code == 409, locked.text

    m2 = _ipc(
        qs,
        eng,
        p,
        "2027-02-28",
        [
            {"boq_item_id": item["Excavate"], "basis": "QTY", "internal_qty": "1000"},
            {"boq_item_id": item["Concrete"], "basis": "PERCENT", "pct_complete": "60"},
            {"boq_item_id": item["Rebar"], "basis": "QTY", "internal_qty": "40"},
            {"variation_id": vo["id"], "basis": "PERCENT", "pct_complete": "100"},
        ],
        materials=[{"description": "Rebar on site", "qty": "10", "rate": "2000"}],
    )
    t2 = m2["totals"]
    assert (t2["gross_to_date"], t2["retention"], t2["advance_recovered"]) == (
        "231050.00",
        "-21000.00",
        "-42000.00",
    )
    assert (t2["previous_certified"], t2["net_this_period"], t2["due_this_period"]) == (
        "27900.00",
        "140150.00",
        "147157.50",
    )

    contract = qs.get(f"{p}/contract").json()
    r = qs.patch(f"{p}/contract", {"taking_over_on": "2027-03-15"}, contract["version"])
    assert r.status_code == 200, r.text
    m3 = _ipc(
        qs,
        eng,
        p,
        "2027-03-31",
        [
            {"boq_item_id": item["Excavate"], "basis": "QTY", "internal_qty": "1000"},
            {"boq_item_id": item["Concrete"], "basis": "PERCENT", "pct_complete": "100"},
            {"boq_item_id": item["Rebar"], "basis": "QTY", "internal_qty": "100"},
            {"variation_id": vo["id"], "basis": "PERCENT", "pct_complete": "100"},
        ],
    )
    t3 = m3["totals"]
    assert (t3["retention"], t3["retention_released"]) == ("-21000.00", "10500.00")
    assert (t3["net_this_period"], t3["vat"], t3["due_this_period"]) == ("200500.00", "10025.00", "210525.00")
    total = sum(Decimal(t["net_this_period"]) for t in (t1, t2, t3))
    assert total == Decimal(t3["gross_to_date"]) - 21000 + 10500 - 42000 == Decimal("368550")

    listed = qs.get(f"{p}/ipcs").json()["items"]
    assert [i["period_no"] for i in listed] == [3, 2, 1] and listed[2]["totals"] == t1
    assert qs.post(f"{p}/ipcs/{m3['id']}/prints?format=xlsx").status_code == 202


def test_claims_defaults_and_indices(app: FastAPI, world: World) -> None:
    _people(world)
    est, qs = Api(app, world, "est"), Api(app, world, "qs")
    eng, boss = Api(app, world, "eng", aal="aal2"), Api(app, world, "boss", aal="aal2")
    p, _, rev = _tender(est)
    preset = boss.get("/settings/contract-defaults").json()
    assert preset["version"] == 1 and preset["rules"]["retention_pct"] == "10"
    assert boss.patch("/settings/contract-defaults", {"retention_pct": "5"}, 0).status_code == 412
    r = boss.patch("/settings/contract-defaults", {"retention_pct": "5", "indexation_enabled": True}, 1)
    assert r.status_code == 200, r.text
    assert (
        r.json()["version"],
        r.json()["rules"]["retention_pct"],
        r.json()["rules"]["claim_full_days"],
    ) == (2, "5.0000", 84)
    r = eng.post(f"{p}/contract/freeze", {"revision_id": rev, "contract_sum": "420000"})
    assert r.status_code == 201 and r.json()["contract"]["rules"]["retention_pct"] == "5.0000", r.text

    r = qs.post(
        f"{p}/claims",
        {"ref": "CL-1", "title": "Late access", "event_date": "2027-01-05", "aware_date": "2027-01-10"},
    )
    assert r.status_code == 201, r.text
    assert (r.json()["notice_due_on"], r.json()["full_due_on"]) == ("2027-02-07", "2027-04-04")
    r = qs.patch(f"{p}/claims/{r.json()['id']}", {"status": "NOTIFIED", "notified_on": "2027-01-20"}, 1)
    assert r.status_code == 200 and r.json()["status"] == "NOTIFIED", r.text

    version = qs.get(f"{p}/contract").json()["version"]
    bad = {
        "fixed_part": "0.3",
        "lines": [{"index_code": "STEEL", "description": "Steel", "weight": "0.8", "base_value": "100"}],
    }
    assert _put(qs, f"{p}/contract/indices", bad, version).status_code == 422
    good = bad | {"fixed_part": "0.2"}
    good["lines"][0]["values"] = {"2027-02": "110"}
    r = _put(qs, f"{p}/contract/indices", good, version)
    assert r.status_code == 200, r.text
    assert _num(qs.get(f"{p}/contract/indices").json()["lines"][0]["values"]) == {"2027-02": Decimal(110)}


def test_sums_milestones_print_and_subcontract(
    app: FastAPI, world: World, worker_engine: Any, clock: Any
) -> None:
    _people(world)
    world.user("solo")
    world.role("SOLO_QS", *QS, "contract.lock", "procurement.edit", "vendor.manage")
    world.role("SOLO_CERT", "ipc.certify")
    world.grant("solo", "SOLO_QS", "ORG", world.org)
    world.grant("solo", "SOLO_CERT", "ORG", world.org)
    est, solo = Api(app, world, "est"), Api(app, world, "solo", aal="aal2")
    eng = Api(app, world, "eng", aal="aal2")
    p, item, _ = _tender(est)
    bill = est.get(f"{p}/boq").json()["items"][0]
    node = est.post(
        f"{p}/nodes/{bill['id']}/children",
        {"node_type": "ITEM", "description": "Dayworks", "unit": "sum", "qty": "1"},
    ).json()["node"]
    r = est.patch(
        f"{p}/items/{node['id']}/pricing",
        {"pricing_mode": "PROVISIONAL", "sum_kind": "DAYWORK", "sum_amount": "5000"},
        node["version"],
    )
    assert r.status_code == 200, r.text
    rev = est.post(f"{p}/revisions", {"label": "Tender 2"}).json()["revision"]["id"]
    r = solo.post(
        f"{p}/contract/freeze",
        {"revision_id": rev, "contract_sum": "425000", "rules": {"retention_cap_pct": "5"}},
    )
    assert r.status_code == 201, r.text
    sums = solo.get(f"{p}/contract/sums").json()["items"]
    assert [(s["kind"], Decimal(s["budget_amount"])) for s in sums] == [("DAYWORK", Decimal(5000))]
    r = solo.post(
        f"{p}/contract/sums/{sums[0]['id']}/entries",
        {"entry_date": "2027-01-20", "description": "Sheet 1", "amount": "1200"},
    )
    assert r.status_code == 201, r.text

    contract = solo.get(f"{p}/contract").json()
    plan = {
        "items": [
            {"boq_item_id": item["Rebar"], "name": "Starter bars", "weight_pct": "40"},
            {"boq_item_id": item["Rebar"], "name": "Columns", "weight_pct": "50"},
        ]
    }
    assert _put(solo, f"{p}/contract/milestones", plan, contract["version"]).status_code == 422
    plan["items"][1]["weight_pct"] = "60"
    r = _put(solo, f"{p}/contract/milestones", plan, contract["version"])
    assert r.status_code == 200, r.text
    starter = next(m for m in r.json()["contract"]["milestones"] if m["name"] == "Starter bars")

    ipc = solo.post(f"{p}/ipcs", {"cutoff_date": "2027-01-31"}).json()["ipc"]
    lines = {"lines": [{"milestone_id": starter["id"], "basis": "MILESTONE", "pct_complete": "100"}]}
    ipc = _put(solo, f"{p}/ipcs/{ipc['id']}/valuations", lines, ipc["version"]).json()["ipc"]
    assert Decimal(ipc["lines"][0]["amount"]) == Decimal(100000)  # 40% of 250,000
    assert _t(ipc["totals"], "contract_sums", "gross_to_date") == (Decimal(1200), Decimal(101200))
    assert solo.post(f"{p}/ipcs/{ipc['id']}/submit").status_code == 200
    r = solo.post(f"{p}/ipcs/{ipc['id']}/certify", {})
    assert r.status_code == 409 and "submitted" in r.json()["title"], r.text  # separation of duties
    assert eng.post(f"{p}/ipcs/{ipc['id']}/certify", {}).status_code == 200

    job = solo.post(f"{p}/ipcs/{ipc['id']}/prints?format=pdf")
    assert job.status_code == 202, job.text
    worker = Runtime(make_sessions(worker_engine), clock)
    ran = jobs.run_due(worker, job_handlers(app.state.adapters))
    assert set(ran) == {"DONE"}, ran
    polled = solo.get(f"{p}/jobs/{job.json()['id']}")  # the web polls the job before it downloads
    assert polled.status_code == 200, polled.text
    assert (polled.json()["kind"], polled.json()["status"]) == ("IPC_PRINT", "DONE")
    assert polled.json()["result"]["download"].endswith(f"/jobs/{job.json()['id']}/file"), polled.json()
    f = solo.client.get(solo.url(f"{p}/jobs/{job.json()['id']}/file"))
    assert f.status_code == 200 and f.content.startswith(b"%PDF"), f.text[:200]

    vendor = solo.post("/vendors", {"name": "Steel Fixers LLC", "kind": "SUBCONTRACTOR"}).json()["id"]
    pkg = solo.post(f"{p}/packages", {"name": "Rebar", "category": "S", "item_ids": [item["Rebar"]]}).json()[
        "id"
    ]
    cid = str(uuid4())
    world.sql(
        "INSERT INTO commitments (id, org_id, project_id, package_id, vendor_id, kind, ref, currency, "
        "amount, created_by) VALUES (:id, :org, :p, :k, :v, 'SUBCONTRACT', 'SC-1', 'AED', 200000, :u)",
        id=cid,
        org=world.org,
        p=p.split("/")[-1],
        k=pkg,
        v=vendor,
        u=world.users["solo"],
    )
    base = f"{p}/commitments/{cid}/certificates"
    sc = solo.post(base, {"period_no": 1, "cutoff_date": "2027-01-31", "gross_amount": "50000"})
    assert sc.status_code == 201, sc.text
    assert solo.post(f"{base}/{sc.json()['id']}/certify", {}).status_code == 409
    r = eng.post(f"{base}/{sc.json()['id']}/certify", {})
    assert r.status_code == 200 and r.json()["status"] == "CERTIFIED", r.text
    assert [c["status"] for c in solo.get(base).json()["items"]] == ["CERTIFIED"]


def test_payment_ledger_is_insert_only_for_the_app(admin_engine: Any) -> None:
    with admin_engine.connect() as c:
        rights = c.execute(
            text(
                "SELECT has_table_privilege('shasmi_app', 'shasmi.ledger_events', p) FROM "
                "unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE']) AS p"
            )
        ).scalars()
        assert list(rights) == [True, True, False, False, False]
