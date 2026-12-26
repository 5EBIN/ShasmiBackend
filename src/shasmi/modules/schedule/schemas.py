"""Wire models for cash flow (track T9): monthly forecast from the IPC plan against certified actuals."""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Amount, StrictModel

__all__ = ["Cashflow", "CashflowMonth", "CashflowPlan", "CashflowSettings", "EarnedValue", "PlanMonth"]

Month = Annotated[str, Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]


class CashflowSettings(StrictModel):
    """Assumptions for the forecast. Null until set; retention and advance come from the contract."""

    payment_delay_days: Annotated[int, Field(ge=0, le=365)] | None = None
    start_month: Month | None = None


class PlanMonth(StrictModel):
    """Planned value of work in one month."""

    month: Month
    planned_value: Amount


class CashflowPlan(StrictModel):
    """Replace the monthly plan."""

    months: Annotated[list[PlanMonth], Field(max_length=240)]


class CashflowMonth(StrictModel):
    """One month: planned and certified value, the cash expected and received, and running totals."""

    month: Month
    planned_value: Amount
    certified_value: Amount | None = None
    cash_in_forecast: Amount
    cash_in_actual: Amount | None = None
    retention_held: Amount
    advance_recovered: Amount
    cumulative_forecast: Amount
    cumulative_actual: Amount | None = None


class Cashflow(StrictModel):
    """The contract's monthly cash flow and S-curve series."""

    project_id: UUID
    settings: CashflowSettings
    months: list[CashflowMonth]
    as_of: date
    version: int


class EarnedValue(StrictModel):
    """Earned value against plan and cost (seam: needs actual cost and a CPM programme)."""

    as_of: date
    planned_value: Amount
    earned_value: Amount
    actual_cost: Amount | None = None
