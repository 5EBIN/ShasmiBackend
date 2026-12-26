"""IPC certificate maths (Sprint 3 T3): a golden three-month contract on the FIDIC 2017 defaults reconciles
to the last decimal, plus retention cap and release, advance repayment, price adjustment and the minimum."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal as D

from shasmi.engine.rounding import RoundingPolicy
from shasmi.modules.post_contract import certificate as c

POLICY = RoundingPolicy()
TERMS = c.Terms(
    contract_sum=D("1000000"),
    retention_pct=D(10),
    retention_cap_pct=D(5),
    release_at_taking_over_pct=D(50),
    advance_amount=D("100000"),
    advance_recovery_pct=D(25),
    advance_recovery_start_pct=D(10),
    vat_pct=D(5),
)


def _run(terms: c.Terms, months: list[c.Progress]) -> list[c.Totals]:
    out, prev = [], c.Previous()
    for p in months:
        t = c.compute(terms, p, prev, POLICY)
        out.append(t)
        prev = t.as_previous()
    return out


def test_golden_three_months() -> None:
    terms = replace(TERMS, taking_over_on=date(2027, 3, 31))
    m1, m2, m3 = _run(
        terms,
        [
            c.Progress(date(2027, 1, 31), D("80000")),
            c.Progress(date(2027, 2, 28), D("300000"), materials_on_site=D("20000")),
            c.Progress(date(2027, 3, 31), D("600000"), D("50000"), D("10000")),
        ],
    )
    # Month 1: under 10% of the contract sum, so no advance repayment yet (14.2.3).
    assert (m1.gross_to_date, m1.retention, m1.advance_recovered) == (D("80000"), D("-8000.00"), D(0))
    assert (m1.net_this_period, m1.vat, m1.due_this_period) == (D("72000.00"), D("3600.00"), D("75600.00"))
    # Month 2: repayment starts at 25% of this IPC's gross; no retention on materials on site (14.3(iii)).
    assert (m2.retention, m2.advance_recovered) == (D("-30000.00"), D("-60000.00"))
    assert (m2.previous_certified, m2.net_this_period, m2.due_this_period) == (
        D("72000.00"),
        D("158000.00"),
        D("165900.00"),
    )
    # Month 3: retention reaches its 5% limit, half comes back at taking-over (14.9); advance fully repaid.
    assert (m3.retention, m3.retention_released, m3.advance_recovered) == (
        D("-50000.00"),
        D("25000.00"),
        D("-100000.00"),
    )
    assert (m3.net_this_period, m3.vat, m3.due_this_period) == (D("305000.00"), D("15250.00"), D("320250.00"))
    # Every IPC reconciles: the periods add up to the certified total to date.
    assert m1.net_this_period + m2.net_this_period + m3.net_this_period == m3.certified_to_date
    assert (
        m3.certified_to_date == m3.gross_to_date + m3.retention + m3.retention_released + m3.advance_recovered
    )


def test_defects_expiry_releases_the_rest() -> None:
    terms = replace(TERMS, taking_over_on=date(2027, 1, 1), defects_expiry_on=date(2028, 1, 1))
    held = c.compute(terms, c.Progress(date(2027, 6, 30), D("400000")), c.Previous(), POLICY)
    assert (held.retention, held.retention_released) == (D("-40000.00"), D("20000.00"))
    done = c.compute(terms, c.Progress(date(2028, 1, 31), D("400000")), held.as_previous(), POLICY)
    assert done.retention_released == D("40000.00") and done.net_this_period == D("20000.00")


def test_price_adjustment_follows_13_7() -> None:
    ix = c.Index("STEEL", D("0.8"), D(100), {"2027-02": D(110)})
    terms = replace(TERMS, advance_amount=None, indexation=True, fixed_part=D("0.2"), indices=(ix,))
    assert c.index_month(date(2027, 3, 31)) == "2027-02"  # 49 days before the cut-off
    t = c.compute(terms, c.Progress(date(2027, 3, 31), D("100000")), c.Previous(), POLICY)
    assert t.price_adjustment == D("8000.00")  # (0.2 + 0.8 x 110/100 - 1) x 100,000
    assert t.retention == D("-10800.00")  # retention applies to the adjustment too
    assert c.price_factor(terms, date(2027, 5, 31)) is None  # no April value yet


def test_missing_rules_and_minimum() -> None:
    bare = c.Terms(D(1000), None, None, None, D(100), None, None)
    assert c.missing_rules(bare) == ["retention_pct", "advance_recovery_pct", "advance_recovery_start_pct"]
    terms = replace(TERMS, min_ipc_amount=D("50000"))
    assert c.compute(terms, c.Progress(date(2027, 1, 31), D("10000")), c.Previous(), POLICY).below_minimum
    assert c.missing_rules(TERMS) == []


def test_variation_value_adds_profit_only_on_cost() -> None:
    assert c.variation_value(D(1000), "INTERNAL", D(5)) == D(1050)
    assert c.variation_value(D(1000), "EXTERNAL", D(5)) == D(1000)


def test_cap_carries_the_rest_forward() -> None:
    first = c.compute(
        TERMS, c.Progress(date(2027, 1, 31), D("80000"), cap_amount=D("50000")), c.Previous(), POLICY
    )
    assert first.net_this_period == D("50000") and first.certified_to_date == D("50000")
    second = c.compute(TERMS, c.Progress(date(2027, 2, 28), D("80000")), first.as_previous(), POLICY)
    assert second.net_this_period == D("22000.00")
