"""/v1/orgs/{org_id}/projects/{project_id}: rate analysis beyond single worksheet lines (track S2).

The worksheet line routes stay in shasmi.api.routes.library (their operation ids are in the client).
This router adds the drawer preview, copying a build-up between items and the project's rate-analysis
list. Build-ups are net cost: the list needs cost.net.read; preview and copy need ra.edit.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi.responses import JSONResponse

from shasmi.api.routes._http import IDEMPOTENT, Cursor, Limit, not_built, router, stub
from shasmi.modules.ra.schemas import RateAnalysisList, Simulate, Simulation, WorksheetChange, WorksheetCopy
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

__all__ = ["routes"]

routes = router("ra", "project")
P = "/orgs/{org_id}/projects/{project_id}"
WS = P + "/items/{node_id}/worksheet"


@routes.post(WS + "/simulate", openapi_extra=stub("S2", IDEMPOTENT), response_model=Simulation)
def simulate_worksheet(
    project_id: UUID,
    node_id: UUID,
    body: Simulate,
    caller: Annotated[Caller, require("ra.edit", bill="node_id", hold=False)],
) -> JSONResponse:
    """Price a proposed build-up for this item without saving it (writes nothing)."""
    not_built("ra.worksheet.simulate", "S2")


@routes.post(WS + "/copy", openapi_extra=stub("S2", IDEMPOTENT), response_model=WorksheetChange)
def copy_worksheet(
    project_id: UUID,
    node_id: UUID,
    body: WorksheetCopy,
    caller: Annotated[Caller, require("ra.edit", bill="node_id", hold=False)],
) -> JSONResponse:
    """Replace or extend this item's build-up with a copy of another item's."""
    not_built("ra.worksheet.copy", "S2")


@routes.get(P + "/rate-analyses", openapi_extra=stub("S2"))
def list_rate_analyses(
    auth: Annotated[Authorized, require("cost.net.read", project="project_id")],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> RateAnalysisList:
    """Items with a build-up, in tree order, with their build-up rates."""
    not_built("rate analysis list", "S2")
