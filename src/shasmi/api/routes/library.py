"""/v1/orgs/{org_id}/projects/{project_id}: resources, recipes and item worksheets (rate build-ups);
/v1/orgs/{org_id}/library: promotions of project rates into the company library (the MASTER project).

The library is the MASTER project's resources, read and edited through the same resource routes. A
promotion is an approval request (RATE_PROMOTION): proposing needs library.rate.propose, deciding needs
library.rate.approve, a CRITICAL key, so a multi-factor (aal2) session.

Resource rates and build-ups are net cost: listing resources leaves base_rate out without
cost.net.read, and recipes and worksheets need cost.net.read to read at all.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Body, Depends, Query, Request
from fastapi.responses import JSONResponse

from shasmi.adapters.db import boq_repo, library_repo, resource_repo
from shasmi.api.routes._http import (
    ACCEPTED,
    IDEMPOTENT,
    VERSIONED,
    VERSIONED_RESPONSES,
    Cursor,
    Limit,
    On,
    dispatch,
    if_match,
    next_cursor,
    offset_of,
    project_of,
    router,
)
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._jobs import Job
from shasmi.modules.approvals.schemas import Decide, Reason
from shasmi.modules.library import promotions
from shasmi.modules.library.commands import RESOURCE_FIELDS, recipe_body
from shasmi.modules.library.schemas import (
    Promotion,
    PromotionChange,
    PromotionCreate,
    PromotionList,
    Recipe,
    RecipeLineCreate,
    RecipeLinePatch,
    Resource,
    ResourceChange,
    ResourceCreate,
    ResourceList,
    ResourcePatch,
    TemplateApply,
)
from shasmi.modules.ra.commands import worksheet_body
from shasmi.modules.ra.schemas import LineChange, LineCreate, LinePatch, Worksheet
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

__all__ = ["org_routes", "routes"]

routes = router("library", "project")
org_routes = router("library", "org")
LIB = "/orgs/{org_id}/library"
PROMO = LIB + "/promotions/{promotion_id}"
P = "/orgs/{org_id}/projects/{project_id}"
RES = P + "/resources/{resource_id}"
WS = P + "/items/{node_id}/worksheet"
MERGE = "application/merge-patch+json"
LIBRARY_RATES = frozenset({"NET_COST"})  # library.read shows the library's own rates


@dataclass(frozen=True, slots=True)
class RecipeLineAt:
    """Path ids of a recipe line."""

    project_id: UUID
    resource_id: UUID
    line_id: UUID


@dataclass(frozen=True, slots=True)
class WorksheetLineAt:
    """Path ids of a worksheet line."""

    project_id: UUID
    node_id: UUID
    line_id: UUID


def _res_version(body: Any) -> Any:
    return body["resource"]["version"] if body.get("resource") else None


def _line_version(body: Any) -> Any:
    return body["line"]["version"] if body.get("line") else None


@routes.get(P + "/resources", response_model_exclude_unset=True)  # redacted fields stay absent (RT-07)
def list_resources(
    auth: Annotated[Authorized, require("project.read", project="project_id")],
    limit: Limit = 100,
    cursor: Cursor = None,
    q: Annotated[str | None, Query(max_length=80)] = None,
    category: Annotated[Literal["M", "L", "P", "S", "O"] | None, Query()] = None,
) -> ResourceList:
    """Resources by code; `q` matches code or description."""
    offset = offset_of(cursor)
    page = {"q": q, "category": category, "limit": limit, "offset": offset}
    rows = resource_repo.resource_list(auth.uow.session, auth.uow.caller.org_id, project_of(auth), page)
    items = _kit.dump_rows(Resource, rows, RESOURCE_FIELDS, auth.decision.field_classes)
    return ResourceList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(rows))})


@routes.get(RES, response_model=Recipe)
def get_resource(
    resource_id: UUID, auth: Annotated[Authorized, require("cost.net.read", project="project_id")]
) -> JSONResponse:
    """A resource with its recipe lines. The ETag is the resource's version."""
    row = resource_repo.resource_get(auth.uow.session, auth.uow.caller.org_id, project_of(auth), resource_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    body = {"resource": _kit.dump(Resource, row, RESOURCE_FIELDS, auth.decision.field_classes)}
    body["lines"] = recipe_body(auth.uow, resource_id)  # type: ignore[assignment]
    return JSONResponse(body, headers={"ETag": f'"{row["version"]}"', "Cache-Control": "no-store"})


@routes.post(P + "/resources", status_code=201, openapi_extra=IDEMPOTENT, response_model=ResourceChange)
def create_resource(
    project_id: UUID,
    body: ResourceCreate,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Add a resource."""
    return dispatch(request, caller, "library.resource.create", body, On(project_id, etag=_res_version))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(RES, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=ResourceChange)
def update_resource(
    project_id: UUID,
    resource_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", project="project_id", hold=False)],
    body: Annotated[ResourcePatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change a resource (merge patch); everything that uses it reprices."""
    on = On(project_id, {"resource_id": resource_id}, if_match(request), _res_version)
    return dispatch(request, caller, "library.resource.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.delete(RES, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=ResourceChange)
def delete_resource(
    project_id: UUID,
    resource_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Remove a resource nothing uses."""
    on = On(project_id, {"resource_id": resource_id}, if_match(request))
    return dispatch(request, caller, "library.resource.delete", None, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(RES + "/lines", status_code=201, openapi_extra=IDEMPOTENT, response_model=ResourceChange)
def create_recipe_line(
    project_id: UUID,
    resource_id: UUID,
    body: RecipeLineCreate,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Add a line to a complex resource's recipe."""
    on = On(project_id, {"resource_id": resource_id}, etag=_res_version)
    return dispatch(request, caller, "library.recipe_line.create", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    RES + "/lines/{line_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=ResourceChange,
)
def update_recipe_line(
    at: Annotated[RecipeLineAt, Depends()],
    request: Request,
    caller: Annotated[Caller, require("ra.edit", project="project_id", hold=False)],
    body: Annotated[RecipeLinePatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change a recipe line (merge patch; If-Match is the line's version)."""
    on = On(
        at.project_id, {"resource_id": at.resource_id, "line_id": at.line_id}, if_match(request), _res_version
    )
    return dispatch(request, caller, "library.recipe_line.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.delete(
    RES + "/lines/{line_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=ResourceChange,
)
def delete_recipe_line(
    project_id: UUID,
    resource_id: UUID,
    line_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Remove a recipe line (If-Match is the line's version)."""
    on = On(project_id, {"resource_id": resource_id, "line_id": line_id}, if_match(request))
    return dispatch(request, caller, "library.recipe_line.delete", None, on)


@routes.get(WS)
def get_worksheet(
    project_id: UUID, node_id: UUID, auth: Annotated[Authorized, require("cost.net.read", bill="node_id")]
) -> Worksheet:
    """An item's worksheet lines with their coefficients and amounts."""
    if (
        project_of(auth) != project_id
        or boq_repo.node_get(auth.uow.session, auth.uow.caller.org_id, project_id, node_id) is None
    ):
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return Worksheet.model_validate({"lines": worksheet_body(auth.uow, node_id)})


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(WS + "/lines", status_code=201, openapi_extra=IDEMPOTENT, response_model=LineChange)
def create_worksheet_line(
    project_id: UUID,
    node_id: UUID,
    body: LineCreate,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", bill="node_id", hold=False)],
) -> JSONResponse:
    """Add a worksheet line to an item."""
    return dispatch(
        request, caller, "ra.line.create", body, On(project_id, {"node_id": node_id}, etag=_line_version)
    )


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    WS + "/lines/{line_id}", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=LineChange
)
def update_worksheet_line(
    at: Annotated[WorksheetLineAt, Depends()],
    request: Request,
    caller: Annotated[Caller, require("ra.edit", bill="node_id", hold=False)],
    body: Annotated[LinePatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change a worksheet line (merge patch)."""
    on = On(at.project_id, {"node_id": at.node_id, "line_id": at.line_id}, if_match(request), _line_version)
    return dispatch(request, caller, "ra.line.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.delete(
    WS + "/lines/{line_id}", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=LineChange
)
def delete_worksheet_line(
    project_id: UUID,
    node_id: UUID,
    line_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("ra.edit", bill="node_id", hold=False)],
) -> JSONResponse:
    """Remove a worksheet line."""
    on = On(project_id, {"node_id": node_id, "line_id": line_id}, if_match(request))
    return dispatch(request, caller, "ra.line.delete", None, on)


# Sprint 2 S2: the company library for its users, library promotions and the company template copy.
# library.read counts held at any scope (ANY_SCOPE_KEYS), and its holders see library rates.


def _library(auth: Authorized) -> UUID:
    row = library_repo.master_project(auth.uow.session, auth.uow.caller.org_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "There is no company library")
    return UUID(str(row["id"]))


@org_routes.get(LIB + "/resources", response_model_exclude_unset=True)
def list_library_resources(
    auth: Annotated[Authorized, require("library.read")],
    limit: Limit = 100,
    cursor: Cursor = None,
    q: Annotated[str | None, Query(max_length=80)] = None,
    category: Annotated[Literal["M", "L", "P", "S", "O"] | None, Query()] = None,
) -> ResourceList:
    """The company library's resources by code, with their rates; `q` matches code or description."""
    offset = offset_of(cursor)
    page = {"q": q, "category": category, "limit": limit, "offset": offset}
    rows = resource_repo.resource_list(auth.uow.session, auth.uow.caller.org_id, _library(auth), page)
    items = _kit.dump_rows(Resource, rows, RESOURCE_FIELDS, LIBRARY_RATES)
    return ResourceList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(rows))})


@org_routes.get(LIB + "/resources/{resource_id}", response_model=Recipe)
def get_library_resource(
    resource_id: UUID, auth: Annotated[Authorized, require("library.read")]
) -> JSONResponse:
    """A library resource with its recipe lines. The ETag is the resource's version."""
    row = resource_repo.resource_get(auth.uow.session, auth.uow.caller.org_id, _library(auth), resource_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    body = {"resource": _kit.dump(Resource, row, RESOURCE_FIELDS, LIBRARY_RATES)}
    body["lines"] = recipe_body(auth.uow, resource_id)  # type: ignore[assignment]
    return JSONResponse(body, headers={"ETag": f'"{row["version"]}"', "Cache-Control": "no-store"})


@routes.post(
    P + "/template/apply",
    status_code=202,
    openapi_extra=IDEMPOTENT,
    responses=ACCEPTED,
    response_model=Job,
)
def apply_template(
    project_id: UUID,
    body: TemplateApply,
    request: Request,
    caller: Annotated[Caller, require("project.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Copy the company template (MASTER project) resources, recipes and markups into this project."""
    reply = dispatch(request, caller, "library.template.apply", body, On(project_id))
    if reply.status_code == 202:
        job = json.loads(bytes(reply.body))["id"]
        reply.headers["Location"] = f"/v1/orgs/{caller.org_id}/projects/{project_id}/jobs/{job}"
    return reply


@org_routes.post(
    LIB + "/promotions", status_code=201, openapi_extra=IDEMPOTENT, response_model=PromotionChange
)
def create_promotion(
    body: PromotionCreate,
    request: Request,
    caller: Annotated[Caller, require("library.rate.propose", hold=False)],
) -> JSONResponse:
    """Propose a project resource's rate for the library (the handler also checks the caller can read
    the source project's net cost)."""
    return dispatch(request, caller, "library.promotion.create", body)


@org_routes.get(LIB + "/promotions")
def list_promotions(
    auth: Annotated[Authorized, require("library.rate.propose")],
    state: Annotated[Literal["SUBMITTED", "APPROVED", "REJECTED", "STALE"] | None, Query()] = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> PromotionList:
    """Promotion requests, newest first, optionally of one state."""
    offset = offset_of(cursor)
    rows = library_repo.promotion_list(
        auth.uow.session, auth.uow.caller.org_id, state, limit=limit, offset=offset
    )
    items = _kit.dump_rows(Promotion, rows, promotions.FIELDS, auth.decision.field_classes)
    return PromotionList.model_validate(
        {"items": items, "next_cursor": next_cursor(offset, limit, len(rows))}
    )


@org_routes.get(PROMO)
def get_promotion(
    promotion_id: UUID, auth: Annotated[Authorized, require("library.rate.propose")]
) -> Promotion:
    """One promotion request with the proposed and current library rates."""
    return Promotion.model_validate(
        promotions.promotion_body(auth.uow, promotion_id, auth.decision.field_classes)
    )


@org_routes.post(PROMO + "/approve", openapi_extra=IDEMPOTENT, response_model=PromotionChange)
def approve_promotion(
    promotion_id: UUID,
    body: Decide,
    request: Request,
    caller: Annotated[Caller, require("library.rate.approve", hold=False)],
) -> JSONResponse:
    """Approve: the library resource takes the proposed rate (rate history keeps the old one)."""
    on = On(None, {"promotion_id": promotion_id})
    return dispatch(request, caller, "library.promotion.approve", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@org_routes.post(PROMO + "/reject", openapi_extra=IDEMPOTENT, response_model=PromotionChange)
def reject_promotion(
    promotion_id: UUID,
    body: Reason,
    request: Request,
    caller: Annotated[Caller, require("library.rate.approve", hold=False)],
) -> JSONResponse:
    """Reject, with a reason."""
    on = On(None, {"promotion_id": promotion_id})
    return dispatch(request, caller, "library.promotion.reject", body, on)
