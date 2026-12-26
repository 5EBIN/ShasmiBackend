"""/v1/orgs/{org_id}/projects/{project_id}/cashflow: monthly cash flow and S-curve from the IPC plan (T9).

Built in Sprint 3 T9 (shasmi.modules.schedule). The forecast runs the contract's IPC rules on the planned
value per month; the payment delay is the cash flow's own setting, the contract's payment period until
someone sets it. Every route needs the frozen contract (404 before). Earned value is a seam: planned value
and the work certified to date; actual cost waits for cost capture.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import Body, Request
from fastapi.responses import JSONResponse

from shasmi.api.routes._http import VERSIONED, VERSIONED_RESPONSES, On, dispatch, if_match, project_of, router
from shasmi.modules.schedule import commands as sc
from shasmi.modules.schedule.schemas import Cashflow, CashflowPlan, CashflowSettings, EarnedValue
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

MERGE = "application/merge-patch+json"
__all__ = ["routes"]

routes = router("cashflow", "project")
CF = "/orgs/{org_id}/projects/{project_id}/cashflow"
PR = "project_id"


def _version(body: Any) -> Any:
    return body.get("version") if isinstance(body, dict) else None


@routes.get(CF)
def get_cashflow(auth: Annotated[Authorized, require("finance.read", project=PR)]) -> Cashflow:
    """The monthly forecast against certified actuals, with running totals for the S-curve."""
    return Cashflow.model_validate(sc.cashflow_body(auth.uow, sc.project_row(auth.uow, project_of(auth))))


@routes.patch(
    CF + "/settings",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=Cashflow,
)
def patch_cashflow_settings(
    project_id: UUID,
    request: Request,
    body: Annotated[CashflowSettings, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("cashflow.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Set the forecast's assumptions (payment delay, start month)."""
    on = On(project_id, {}, if_match(request), _version)
    return dispatch(request, caller, "cashflow.settings.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.put(CF + "/plan", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Cashflow)
def set_cashflow_plan(
    project_id: UUID,
    request: Request,
    body: CashflowPlan,
    caller: Annotated[Caller, require("cashflow.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Replace the planned value per month."""
    on = On(project_id, {}, if_match(request), _version)
    return dispatch(request, caller, "cashflow.plan.set", body, on)


@routes.get(CF + "/earned-value")
def get_earned_value(auth: Annotated[Authorized, require("finance.read", project=PR)]) -> EarnedValue:
    """Earned value against plan (seam: planned value and work certified to date; no actual cost yet)."""
    return EarnedValue.model_validate(
        sc.earned_value_body(auth.uow, sc.project_row(auth.uow, project_of(auth)))
    )
