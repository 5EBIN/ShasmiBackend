"""Cash flow maths (Sprint 3 T9): a golden three-month plan on the FIDIC 2017 preset (retention held and
released, advance received and repaid, the payment delay), the minimum IPC, index suggestions through the
ForecastPort seam, actuals against as-of, and earned value."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal as D

from shasmi.engine.rounding import RoundingPolicy
from shasmi.modules.post_contract import certificate as c
from shasmi.modules.schedule import cashflow as cf

POLICY = RoundingPolicy()
TERMS = c.Terms(
    contract_sum=D("420000"),
    retention_pct=D(10),
    retention_cap_pct=D(5),
    release_at_taking_over_pct=D(50),
    advance_amount=D("42000"),
    advance_recovery_pct=D(25),
    advance_recovery_start_pct=D(10),
    vat_pct=D(5),
)
PLAN = cf.Plan(
    {date(2027, 1, 1): D("100000"), date(2027, 2, 1): D("200000"), date(2027, 3, 1): D("120000")}, 56
)
EARLY = date(2026, 12, 1)


def _cash(months: list[cf.Month]) -> dict[str, D]:
    return {cf.month_of(m.month).isoformat()[:7]: m.cash_in_forecast for m in months if m.cash_in_forecast}


def test_golden_plan_reconciles() -> None:
    months = cf.forecast(TERMS, PLAN, cf.Record(EARLY), POLICY)
    # Advance received in the first month; each certificate's net 56 days after its cut-off (FIDIC 14.7).
    assert _cash(months) == {
        "2027-01": D(42000),
        "2027-03": D(65000),
        "2027-04": D(172000),
        "2027-05": D(120000),
    }
    jan, feb = months[:2]
    assert (jan.retention_held, jan.advance_recovered) == (D(10000), D(25000))
    assert (feb.retention_held, feb.advance_recovered) == (D(21000), D(42000))  # cap 5%, advance repaid
    # Without taking-over the retention stays held: cash in = contract sum less retention.
    assert months[-1].cumulative_forecast == D(399000) and months[-1].retention_held == D(21000)
    assert [m.planned_value for m in months] == [D(100000), D(200000), D(120000), D(0), D(0)]
    assert all(m.cash_in_actual is None and m.cumulative_actual is None for m in months)  # all after as-of


def test_retention_released_at_taking_over_and_defects_expiry() -> None:
    terms = replace(TERMS, taking_over_on=date(2027, 3, 15), defects_expiry_on=date(2028, 3, 15))
    months = cf.forecast(terms, PLAN, cf.Record(EARLY), POLICY)
    cash = _cash(months)
    assert cash["2027-05"] == D(130500)  # March certificate releases half (14.9)
    assert cash["2028-05"] == D(10500)  # the rest once the defects period has expired
    by = {m.month: m for m in months}
    assert by[date(2027, 3, 1)].retention_held == D(10500) and by[date(2028, 3, 1)].retention_held == 0
    assert months[-1].cumulative_forecast == D(420000) and months[-1].month == date(2028, 5, 1)


def test_minimum_ipc_rolls_into_next_month() -> None:
    months = cf.forecast(replace(TERMS, min_ipc_amount=D(70000)), PLAN, cf.Record(EARLY), POLICY)
    cash = _cash(months)
    assert "2027-03" not in cash and cash["2027-04"] == D(237000)  # January's 65,000 is not certified alone
    assert months[0].retention_held == 0 and months[1].retention_held == D(21000)


def test_start_month_and_delay() -> None:
    plan = replace(PLAN, delay_days=0, start_month=date(2026, 11, 1))
    months = cf.forecast(TERMS, plan, cf.Record(EARLY), POLICY)
    assert months[0].month == date(2026, 11, 1) and months[0].cash_in_forecast == D(42000)
    assert _cash(months)["2027-01"] == D(65000)  # paid in the month certified
    assert cf.forecast(TERMS, replace(PLAN, months={}), cf.Record(EARLY), POLICY) == []


class _Suggest:
    def __init__(self) -> None:
        self.asked: list[str] = []

    def suggest(self, code: str, months: Sequence[str]) -> Mapping[str, D]:
        self.asked.extend(months)
        return {m: D(110) for m in months}


def test_index_forecast_feeds_only_missing_months() -> None:
    steel = c.Index("STEEL", D("0.5"), D(100), {"2026-12": D(120)})
    terms = replace(TERMS, indexation=True, fixed_part=D("0.5"), indices=(steel,))
    plain = cf.forecast(terms, PLAN, cf.Record(EARLY), POLICY)
    # January's index month (49 days back) is published: Pn - 1 = 0.5 + 0.5 x 1.2 - 1 = 0.1 on 100,000.
    # February and March have no value, so no adjustment without a forecast.
    assert plain[-1].cumulative_forecast == D(409000)
    fc = _Suggest()
    months = cf.forecast(terms, PLAN, cf.Record(EARLY), POLICY, fc)
    assert fc.asked == ["2027-01", "2027-02"]
    # Suggested 110: 0.05 on February's 200,000 and March's 120,000.
    assert months[-1].cumulative_forecast == D(425000)


def test_actuals_up_to_as_of() -> None:
    actuals = [
        cf.Actual(date(2027, 1, 31), D(31000), D(27900), date(2027, 3, 20)),
        cf.Actual(date(2027, 2, 28), D(231050), D(140150)),
    ]
    months = cf.forecast(TERMS, PLAN, cf.Record(date(2027, 4, 10), actuals), POLICY)
    by = {m.month: m for m in months}
    assert by[date(2027, 1, 1)].certified_value == D(31000)
    assert by[date(2027, 2, 1)].certified_value == D(200050)
    assert by[date(2027, 3, 1)].certified_value is None
    assert by[date(2027, 3, 1)].cash_in_actual == D(27900) and by[date(2027, 4, 1)].cash_in_actual == 0
    assert by[date(2027, 4, 1)].cumulative_actual == D(27900)
    assert by[date(2027, 5, 1)].cash_in_actual is None and by[date(2027, 5, 1)].cumulative_actual is None


def test_earned_value_and_month_helpers() -> None:
    assert cf.earned_value(PLAN.months, D(231050), date(2027, 2, 10)) == (D(300000), D(231050))
    assert cf.add_months(date(2027, 11, 1), 3) == date(2028, 2, 1)
    assert cf.month_end(date(2028, 2, 1)) == date(2028, 2, 29)
