"""The deep compare's arithmetic (Sprint 3 T1): every change in the tender total is split into causes that
add up to it exactly, item by item and in total, whatever the quantities, rates and rounding policy."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from hypothesis import given, settings
from hypothesis import strategies as st

from shasmi.core.money import RoundingMode
from shasmi.engine.rounding import RoundingPolicy
from shasmi.modules.revisions.compare import CAUSES, compare_buildups, compare_items, compare_resources

P = RoundingPolicy()
ZERO = Decimal(0)


def item(node: UUID, qty: str | None, rate: str, policy: RoundingPolicy = P, **kw: Any) -> dict[str, Any]:
    q = None if qty is None else Decimal(qty)
    total = kw.pop("total", None)
    gross = (
        Decimal(total) if total is not None else (policy.extend(q, Decimal(rate)) if q is not None else ZERO)
    )
    return {"node_id": node, "ref_code": kw.pop("ref", "A1"), "description": "d", "unit": "m3",
            "status": kw.pop("status", "ACTIVE"), "pricing_mode": "PLUG", "parent_id": None, "qty": q,
            "gross_unit_rate": Decimal(rate), "gross_total": gross} | kw  # fmt: skip


def total(rows: list[dict[str, Any]]) -> Decimal:
    return sum((r["gross_total"] for r in rows if r["status"] == "ACTIVE"), ZERO)


def test_quantity_rate_split_and_rounding() -> None:
    a, b, c, d = uuid4(), uuid4(), uuid4(), uuid4()
    old = [item(a, "1250", "3.6"), item(b, "2", "5", ref="A2"), item(c, "1", "10", ref="A3")]
    new = [item(a, "1410", "3.65"), item(d, "4", "2.5", ref="A4"), item(c, "1", "10", ref="A3")]
    got = compare_items(old, new, (total(old), total(new)), P)
    causes = got.by_cause
    assert causes["QUANTITY"] == Decimal("576.00")  # 160 x 3.60
    assert causes["RATE"] == Decimal("70.50")  # 0.05 x 1410
    assert causes["ADDED"] == Decimal("10.00") and causes["REMOVED"] == Decimal("-10.00")
    assert causes["ROUNDING"] == 0 and causes["OTHER"] == 0
    assert sum(causes.values(), ZERO) == total(new) - total(old)
    assert [ln["key"] for ln in got.lines] == ["A1", "A4", "A2"]  # by money impact; A3 unchanged
    first = got.lines[0]
    assert first["change"] == "CHANGED" and first["fields"] == ["qty", "gross_unit_rate", "gross_total"]
    assert first["effect"] == Decimal("646.50") and first["old_qty"] == Decimal("1250")


def test_status_amount_wording_and_other() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    old = [item(a, "10", "100"), item(b, None, "0", ref="PS1", total="5000"), item(c, "1", "1", ref="N")]
    new = [item(a, "10", "100", status="OMITTED", total="0"), item(b, None, "0", ref="PS1", total="7500"),
           item(c, "1", "1", ref="N", description="new words")]  # fmt: skip
    got = compare_items(old, new, (Decimal("6001.00"), Decimal("7501.00") + Decimal("0.25")), P)
    assert got.by_cause["STATUS"] == Decimal("-1000.00")
    assert got.by_cause["AMOUNT"] == Decimal("2500")
    assert got.by_cause["OTHER"] == Decimal("0.25")  # a tender total not carried by items is still explained
    assert sum(got.by_cause.values(), ZERO) == Decimal("1500.25")
    wording = next(ln for ln in got.lines if ln["key"] == "N")
    assert wording["fields"] == ["description"] and wording["effect"] == 0


qty = st.decimals(min_value=-500, max_value=5000, places=3, allow_nan=False, allow_infinity=False)
rate = st.decimals(min_value=0, max_value=900, places=5, allow_nan=False, allow_infinity=False)
policies = st.builds(
    RoundingPolicy,
    rate_dp=st.integers(0, 4),
    amount_dp=st.integers(0, 3),
    round_rate_before_amount=st.booleans(),
    mode=st.sampled_from(list(RoundingMode)),
)


@settings(max_examples=300, deadline=None)
@given(
    pol=policies,
    pairs=st.lists(
        st.tuples(st.none() | st.tuples(qty, rate), st.none() | st.tuples(qty, rate)), max_size=12
    ),
)
def test_causes_always_add_up_exactly(pol: RoundingPolicy, pairs: list[Any]) -> None:
    old: list[dict[str, Any]] = []
    new: list[dict[str, Any]] = []
    for i, (o, n) in enumerate(pairs):
        node = UUID(int=i + 1)
        if o is not None:
            old.append(item(node, str(o[0]), str(o[1]), pol, ref=f"I{i}"))
        if n is not None:
            new.append(item(node, str(n[0]), str(n[1]), pol, ref=f"I{i}"))
    got = compare_items(old, new, (total(old), total(new)), pol)
    assert set(got.by_cause) == set(CAUSES)
    assert sum(got.by_cause.values(), ZERO) == total(new) - total(old)
    assert got.by_cause["OTHER"] == 0
    assert sum((ln["effect"] for ln in got.lines), ZERO) == total(new) - total(old)


def _line(line: UUID, amount: str, coeff: str = "1", **kw: Any) -> dict[str, Any]:
    return {"line_id": line, "item_node_id": kw.pop("item", UUID(int=1)), "ref_code": "A1",
            "qty": Decimal("10"), "line_type": "RESOURCE", "resource_id": None,
            "resource_code": kw.pop("code", "M1"), "var_name": None, "label": None, "formula_expr": coeff,
            "coefficient": Decimal(coeff), "wastage_pct": ZERO, "per": Decimal(1),
            "line_amount": Decimal(amount)} | kw  # fmt: skip


def test_buildup_lines_with_and_without_net_cost() -> None:
    a, b = uuid4(), uuid4()
    old = [_line(a, "140.25", "1"), _line(b, "18", "0.5", code="P1")]
    new = [_line(a, "147.60", "1"), _line(b, "18", "0.5", code="P1", label="pump")]
    seen = compare_buildups(old, new, P, net=True)
    assert [ln["key"] for ln in seen] == ["A1 / M1", "A1 / P1"]
    assert seen[0]["fields"] == ["line_amount"] and seen[0]["effect"] == Decimal("73.50")
    assert seen[0]["old_rate"] == Decimal("140.25")
    hidden = compare_buildups(old, new, P, net=False)
    assert [ln["key"] for ln in hidden] == ["A1 / P1"]  # a rate-only change is net cost: left out
    assert "effect" not in hidden[0] and "old_rate" not in hidden[0]


def test_resources_added_removed_changed() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()

    def res(rid: UUID, code: str, rate_: str, demand: str) -> dict[str, Any]:
        return {"resource_id": rid, "resource_code": code, "resource_kind": "SIMPLE", "category": "M",
                "description": code, "unit": "t", "currency": None, "per": Decimal(1),
                "base_rate": Decimal(rate_), "net_qty": Decimal(demand)}  # fmt: skip

    old = [res(a, "M1", "300", "3.5"), res(b, "M2", "10", "1")]
    new = [res(a, "M1", "320", "3.5"), res(c, "M3", "5", "2")]
    got = compare_resources(old, new, P, net=True)
    assert [(ln["key"], ln["change"], ln["effect"]) for ln in got] == [
        ("M1", "CHANGED", Decimal("70.00")),
        ("M3", "ADDED", Decimal("10.00")),  # equal impact: the new side's order, then removed lines
        ("M2", "REMOVED", Decimal("-10.00")),
    ]
    assert [ln["key"] for ln in compare_resources(old, new, P, net=False)] == ["M3", "M2"]  # M1: rate only
