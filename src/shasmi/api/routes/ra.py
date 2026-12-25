"""/v1/orgs/{org_id}/projects/{project_id}: rate analysis beyond single worksheet lines (track S2).

The worksheet line routes stay in shasmi.api.routes.library (their operation ids are in the client).
This router adds the drawer preview, copying a build-up between items and the project's rate-analysis
list. Build-ups are net cost: the list needs cost.net.read; the preview needs ra.edit and cost.net.read
(it writes nothing, so its Idempotency-Key is accepted and not needed); copy needs ra.edit, and
cost.net.read in the source project when copying from another one.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse

from shasmi.api.routes._http import (
    IDEMPOTENT,
    Cursor,
    Limit,
    On,
    dispatch,
    next_cursor,
    offset_of,
    project_of,
    router,
)
from shasmi.modules.ra import preview
from shasmi.modules.ra.schemas import RateAnalysisList, Simulate, Simulation, WorksheetChange, WorksheetCopy
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

__all__ = ["routes"]

routes = router("ra", "project")
P = "/orgs/{org_id}/projects/{project_id}"
WS = P + "/items/{node_id}/worksheet"


@routes.post(WS + "/simulate", openapi_extra=IDEMPOTENT, response_model=Simulation)
def simulate_worksheet(
    project_id: UUID,
    node_id: UUID,
    body: Simulate,
    auth: Annotated[Authorized, require("ra.edit", bill="node_id")],
) -> JSONResponse:
    """Price a proposed build-up for this item without saving it (writes nothing)."""
    out = preview.simulate(auth, project_id, node_id, body)
    return JSONResponse(
        Simulation.model_validate(out).model_dump(mode="json"), headers={"Cache-Control": "no-store"}
    )


@routes.post(WS + "/copy", openapi_extra=IDEMPOTENT, response_model=WorksheetChange)
def copy_worksheet(
    project_id: UUID,
    node_id: UUID,
    body: WorksheetCopy,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", bill="node_id", hold=False)],
) -> JSONResponse:
    """Replace or extend this item's build-up with a copy of another item's."""
    return dispatch(request, caller, "ra.worksheet.copy", body, On(project_id, {"node_id": node_id}))


@routes.get(P + "/rate-analyses")
def list_rate_analyses(
    auth: Annotated[Authorized, require("cost.net.read", project="project_id")],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> RateAnalysisList:
    """Items with a build-up, in tree order, with their build-up rates."""
    offset = offset_of(cursor)
    items = preview.rate_analyses(auth, project_of(auth), limit=limit, offset=offset)
    return RateAnalysisList.model_validate(
        {"items": items, "next_cursor": next_cursor(offset, limit, len(items))}
    )
