"""Wire models for projects and their exchange rates."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import available_timezones

from pydantic import AfterValidator, Field

from shasmi.api.types import Amount, Factor, StrictModel

__all__ = [
    "DB_TO_WIRE",
    "WIRE_TO_DB",
    "Currency",
    "FxRate",
    "FxRateCreate",
    "FxRateList",
    "FxRatePatch",
    "Project",
    "ProjectCreate",
    "ProjectList",
    "ProjectPatch",
    "rename",
]

_ZONES = frozenset(available_timezones())


def _zone(value: str) -> str:
    if value not in _ZONES:
        raise ValueError("unknown time zone")
    return value


WIRE_TO_DB = {"unit_decimals": "rounding_rate_dp", "extension_decimals": "rounding_amount_dp"}
DB_TO_WIRE = {v: k for k, v in WIRE_TO_DB.items()}


def rename(values: Mapping[str, Any], names: Mapping[str, str]) -> dict[str, Any]:
    """Rename keys: WIRE_TO_DB for wire -> columns, DB_TO_WIRE back (rounding places aren't called rate or
    amount on the wire, so the money-as-string contract check (C19) reads them right)."""
    return {names.get(k, k): v for k, v in values.items()}


Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Code = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-/ ]*$")]
Name = Annotated[str, Field(min_length=1, max_length=200)]
Text = Annotated[str, Field(max_length=200)]
Zone = Annotated[str, Field(max_length=64, pattern=r"^[A-Za-z0-9_+\-/]+$"), AfterValidator(_zone)]
RateDp = Annotated[int, Field(ge=0, le=8)]
AmountDp = Annotated[int, Field(ge=0, le=4)]
Mode = Literal["HALF_UP", "HALF_EVEN"]


class ProjectCreate(StrictModel):
    """A new project. Markups are copied from the org's MASTER project (the company template).

    `unit_decimals` (0-8) rounds unit rates and `extension_decimals` (0-4) rounds qty x rate amounts.
    """

    code: Code
    name: Name
    currency: Currency
    kind: Literal["TENDER", "MASTER", "HISTORICAL"] = "TENDER"
    client_name: Text | None = None
    region: Text | None = None
    project_type: Text | None = None
    measurement_std: Text | None = None
    base_date: date | None = None
    time_zone: Zone = "Asia/Dubai"
    unit_decimals: RateDp = 2
    extension_decimals: AmountDp = 2
    round_rate_before_amt: bool = True
    rounding_mode: Mode = "HALF_UP"


class ProjectPatch(StrictModel):
    """JSON merge patch (RFC 7396) of project settings: absent = unchanged, null = cleared."""

    code: Code | None = None
    name: Name | None = None
    currency: Currency | None = None
    client_name: Text | None = None
    region: Text | None = None
    project_type: Text | None = None
    measurement_std: Text | None = None
    base_date: date | None = None
    time_zone: Zone | None = None
    unit_decimals: RateDp | None = None
    extension_decimals: AmountDp | None = None
    round_rate_before_amt: bool | None = None
    rounding_mode: Mode | None = None


class Project(StrictModel):
    """A project. `net_total` is left out for callers without net-cost access."""

    id: UUID
    code: str
    name: str
    kind: str
    stage: str
    client_name: str | None
    region: str | None
    project_type: str | None
    measurement_std: str | None
    currency: str
    base_date: date | None
    time_zone: str
    unit_decimals: int
    extension_decimals: int
    round_rate_before_amt: bool
    rounding_mode: str
    version: int
    archived_at: datetime | None
    locked_at: datetime | None
    gross_total: Amount
    net_total: Amount | None = None
    created_at: datetime


class ProjectList(StrictModel):
    """A page of projects."""

    items: list[Project]
    next_cursor: str | None


class FxRateCreate(StrictModel):
    """An exchange rate into the project currency: 1 `currency` = `rate` project currency."""

    currency: Currency
    rate: Factor
    rate_date: date | None = None
    source: Text | None = None


class FxRatePatch(StrictModel):
    """Merge patch of an exchange rate."""

    rate: Factor | None = None
    rate_date: date | None = None
    source: Text | None = None


class FxRate(StrictModel):
    """An exchange rate."""

    id: UUID
    currency: str
    rate: Factor
    rate_date: date | None
    source: str | None
    version: int


class FxRateList(StrictModel):
    """A project's exchange rates (a handful per project, so not paged)."""

    rates: list[FxRate]
