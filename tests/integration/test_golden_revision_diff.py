"""Golden revision diff (Sprint 3 T8): one realistic tender, frozen, changed the ways an addendum changes a
tender, frozen again, and compared by BOQ lines, build-ups and resources over HTTP on real Postgres.

Two checks, the approval-test pattern (a golden master, as in Feathers' characterisation tests): every
figure of the three compare reports must equal the reviewed file `tests/fixtures/golden/revision_diff.json`,
and in every scope the causes and the line effects add up exactly to the change in the tender total. A real
change to the engine's arithmetic shows as a diff of that file in review. To write it again after such a
change: `SHASMI_UPDATE_GOLDEN=1 pytest tests/integration/test_golden_revision_diff.py`; the run then fails
on purpose, so a rewrite never passes unseen.
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from shasmi.platform.uow import Runtime

from .api_kit import Api, estimator, make_app
from .conftest import World
from .test_api_boq import Boq

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "golden" / "revision_diff.json"
SCOPES = ("BOQ", "BUILDUPS", "RESOURCES")


@pytest.fixture
def app(rt: Runtime) -> FastAPI:
    return make_app(rt)


def _ok(r: Any, status: int = 200) -> Any:
    assert r.status_code == status, r.text
    return r.json()


def _res(b: Boq, code: str, cat: str, unit: str, rate: str) -> dict[str, Any]:
    body = {"resource_code": code, "category": cat, "description": code, "unit": unit, "base_rate": rate}
    return _ok(b.api.post(f"{b.p}/resources", body), 201)["resource"]


def _worksheet(b: Boq, item: dict[str, Any], lines: list[tuple[dict[str, Any], str, str | None]]) -> None:
    node = _ok(b.price(item, pricing_mode="WORKSHEET"))["node"]
    for res, formula, wastage in lines:
        body: dict[str, Any] = {"line_type": "RESOURCE", "resource_id": res["id"], "formula_expr": formula}
        if wastage is not None:
            body["wastage_pct"] = wastage
        _ok(b.api.post(f"{b.p}/items/{node['id']}/worksheet/lines", body), 201)


def _tender(b: Boq) -> dict[str, Any]:
    """Two bills; worksheet items over shared resources, plugs, a lump sum; compound markups."""
    cem = _res(b, "M1002", "M", "t", "312.50")
    sand = _res(b, "M1101", "M", "m3", "85")
    block = _res(b, "M2001", "M", "nr", "3.15")
    mason = _res(b, "L1001", "L", "hr", "17.75")
    mixer = _res(b, "P3001", "P", "hr", "42")
    sub = b.bill("Substructure", ref_code="B1")
    sup = b.bill("Superstructure", ref_code="B2")
    lvl = b.child(sup["id"], "LEVEL", ref_code="B2.1", description="Walls")
    it: dict[str, Any] = {}
    it["B1.1"] = b.child(sub["id"], qty="86.4", ref_code="B1.1", unit="m3", description="Mass concrete C15")
    _worksheet(
        b,
        it["B1.1"],
        [(cem, "0.27", "2.5"), (sand, "0.45", "5"), (mason, "1.8", None), (mixer, "0.35", None)],
    )
    it["B1.2"] = b.child(sub["id"], qty="240", ref_code="B1.2", unit="m2", description="Polythene DPM")
    _ok(b.price(it["B1.2"], pricing_mode="PLUG", plug_rate="6.35"))
    it["B1.3"] = b.child(sub["id"], qty="1", ref_code="B1.3", unit="item", description="Dewatering")
    _ok(b.price(it["B1.3"], pricing_mode="PLUG", lump_sum="18500"))
    it["B2.1.1"] = b.child(lvl["id"], qty="912.35", ref_code="B2.1.1", unit="m2", description="Blockwork 200")
    _worksheet(
        b,
        it["B2.1.1"],
        [(block, "12.5", "5"), (cem, "0.012", None), (sand, "0.028", None), (mason, "0.95", None)],
    )
    it["B2.1.2"] = b.child(lvl["id"], qty="1824.7", ref_code="B2.1.2", unit="m2", description="Plaster 20 mm")
    _worksheet(b, it["B2.1.2"], [(cem, "0.0068", "10"), (sand, "0.022", "10"), (mason, "0.42", None)])
    it["B2.2"] = b.child(sup["id"], qty="64", ref_code="B2.2", unit="m", description="Movement joints")
    _ok(b.price(it["B2.2"], pricing_mode="PLUG", plug_rate="27.80"))
    _ok(
        b.api.post(
            f"{b.p}/markups", {"label": "Overheads", "kind": "PERCENT", "value": "7.5", "sort_order": 1}
        ),
        201,
    )
    profit = _ok(
        b.api.post(f"{b.p}/markups", {"label": "Profit", "kind": "PERCENT", "value": "5", "sort_order": 2}),
        201,
    )["rule"]
    profit = _ok(b.api.patch(f"{b.p}/markups/{profit['id']}", {"compound": True}, profit["version"]))["rule"]
    return {"items": it, "cem": cem, "mason": mason, "sup": sup, "profit": profit}


def _addendum(b: Boq, t: dict[str, Any]) -> None:
    """Quantities re-measured, a resource repriced, a plug changed, a line omitted and one added."""
    it = {k: b.node(v["id"]) for k, v in t["items"].items()}
    _ok(b.api.patch(f"{b.p}/items/{it['B1.1']['id']}/quantity", {"qty": "91.125"}, it["B1.1"]["version"]))
    _ok(b.api.patch(f"{b.p}/items/{it['B2.1.1']['id']}/quantity", {"qty": "887.6"}, it["B2.1.1"]["version"]))
    _ok(b.api.patch(f"{b.p}/resources/{t['cem']['id']}", {"base_rate": "329.40"}, t["cem"]["version"]))
    _ok(b.api.patch(f"{b.p}/resources/{t['mason']['id']}", {"base_rate": "18.60"}, t["mason"]["version"]))
    _ok(b.price(b.node(it["B2.2"]["id"]), pricing_mode="PLUG", plug_rate="31.15"))
    _ok(b.api.delete(f"{b.p}/nodes/{it['B1.2']['id']}", it["B1.2"]["version"]))
    added = b.child(t["sup"]["id"], qty="410.5", ref_code="B2.3", unit="m2", description="Waterproof render")
    _ok(b.price(added, pricing_mode="PLUG", plug_rate="44.95"))


def _units(v: str) -> Decimal:
    return Decimal(v)


def _oracle_rates() -> dict[str, tuple[Decimal, Decimal]]:
    """Gross unit rates (old, new) worked out here from the build-ups, independent of the engine: line =
    coefficient x base rate x (1 + wastage), net = sum of lines, gross = net x 1.075 x 1.05 (compound
    markups), rounded once to the project's 2 rate places, half up."""
    mark = Decimal("1.075") * Decimal("1.05")

    def gross(net: Decimal) -> Decimal:
        return (net * mark).quantize(Decimal("0.01"), "ROUND_HALF_UP")

    def rates(cem: str, mason: str) -> dict[str, Decimal]:
        c, m = Decimal(cem), Decimal(mason)
        return {
            "B1.1": gross(
                Decimal("0.27") * c * Decimal("1.025")
                + Decimal("0.45") * 85 * Decimal("1.05")
                + Decimal("1.8") * m
                + Decimal("0.35") * 42
            ),
            "B2.1.1": gross(
                Decimal("12.5") * Decimal("3.15") * Decimal("1.05")
                + Decimal("0.012") * c
                + Decimal("0.028") * 85
                + Decimal("0.95") * m
            ),
            "B2.1.2": gross(
                Decimal("0.0068") * c * Decimal("1.1")
                + Decimal("0.022") * 85 * Decimal("1.1")
                + Decimal("0.42") * m
            ),
        }

    old, new = rates("312.50", "17.75"), rates("329.40", "18.60")
    plugs = {"B2.2": (gross(Decimal("27.80")), gross(Decimal("31.15")))}
    return {k: (old[k], new[k]) for k in old} | plugs


def _report(rep: dict[str, Any]) -> dict[str, Any]:
    """The report without ids (they change every run): totals, causes and every line by its key."""
    lines = []
    for x in rep["items"]:
        keep = {k: v for k, v in x.items() if not k.endswith("_id")}
        lines.append(keep)
    return {
        "base_total": rep["base_total"],
        "against_total": rep["against_total"],
        "by_cause": dict(sorted(rep["by_cause"].items())),
        "items": lines,
    }


def test_golden_revision_diff(world: World, app: FastAPI) -> None:
    estimator(world)
    b = Boq(Api(app, world, "est"), "GOLD-1")
    tender = _tender(b)
    issue = _ok(b.api.post(f"{b.p}/revisions", {"label": "Tender issue"}), 201)["revision"]
    _addendum(b, tender)
    add1 = _ok(b.api.post(f"{b.p}/revisions", {"label": "Addendum 1"}), 201)["revision"]
    change = _units(add1["gross_total"]) - _units(issue["gross_total"])
    assert change != 0

    got: dict[str, Any] = {"tender_issue": issue["gross_total"], "addendum_1": add1["gross_total"]}
    for scope in SCOPES:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            q: dict[str, Any] = {"against": issue["id"], "scope": scope, "limit": 50}
            if cursor:
                q["cursor"] = cursor
            page = _ok(b.api.get(f"{b.p}/revisions/{add1['id']}/compare", **q))
            items += page["items"]
            if not (cursor := page["next_cursor"]):
                break
        rep = page | {"items": items}
        assert _units(rep["base_total"]) - _units(rep["against_total"]) == change, scope
        assert sum((_units(v) for v in rep["by_cause"].values()), Decimal(0)) == change, f"{scope}: causes"
        if scope == "BOQ":  # build-up and resource lines explain rates, not the total line by line
            assert sum((_units(x["effect"]) for x in rep["items"]), Decimal(0)) == change, "line effects"
        got[scope] = _report(rep)
        if scope == "BOQ":
            for key, (old, new) in _oracle_rates().items():
                line = next(x for x in rep["items"] if x["key"] == key)
                assert (_units(line["old_rate"]), _units(line["new_rate"])) == (old, new), key

    if os.environ.get("SHASMI_UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        pytest.fail(f"wrote {GOLDEN.name}: review the diff, then run again without SHASMI_UPDATE_GOLDEN")
    assert GOLDEN.exists(), f"no golden file: run once with SHASMI_UPDATE_GOLDEN=1 and review {GOLDEN.name}"
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert got == want
