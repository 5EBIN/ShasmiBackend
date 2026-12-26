"""/v1/orgs/{org_id}/projects/{project_id}/cashflow: monthly cash flow and S-curve from the IPC plan (T9).

Sprint 3 T0 contract: every route has its final shape and permission check and answers 501 until T9
builds it. Retention and advance recovery come from the contract's rules; the payment delay is a
per-contract setting, null until someone sets it. Earned value is a seam (it needs actual cost and a
CPM programme).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Body
from fastapi.responses import JSONResponse

from shasmi.api.routes._http import VERSIONED, VERSIONED_RESPONSES, not_built, router, stub
from shasmi.modules.schedule.schemas import Cashflow, CashflowPlan, CashflowSettings, EarnedValue
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

MERGE = "application/merge-patch+json"
__all__ = ["routes"]

routes = router("cashflow", "project")
CF = "/orgs/{org_id}/projects/{project_id}/cashflow"
PR = "project_id"


@routes.get(CF, openapi_extra=stub("T9"))
def get_cashflow(auth: Annotated[Authorized, require("finance.read", project=PR)]) -> Cashflow:
    """The monthly forecast against certified actuals, with running totals for the S-curve."""
    not_built("cashflow read", "T9")


@routes.patch(
    CF + "/settings",
    openapi_extra=stub("T9", VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=Cashflow,
)
def patch_cashflow_settings(
    body: Annotated[CashflowSettings, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("cashflow.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Set the forecast's assumptions (payment delay, start month)."""
    not_built("cashflow.settings.update", "T9")


@routes.put(
    CF + "/plan", openapi_extra=stub("T9", VERSIONED), responses=VERSIONED_RESPONSES, response_model=Cashflow
)
def set_cashflow_plan(
    body: CashflowPlan, caller: Annotated[Caller, require("cashflow.edit", project=PR, hold=False)]
) -> JSONResponse:
    """Replace the planned value per month."""
    not_built("cashflow.plan.set", "T9")


@routes.get(CF + "/earned-value", openapi_extra=stub("T9"))
def get_earned_value(auth: Annotated[Authorized, require("finance.read", project=PR)]) -> EarnedValue:
    """Earned value against plan (seam)."""
    not_built("earned value read", "T9")
