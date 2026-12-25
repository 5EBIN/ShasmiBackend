"""/v1/orgs/{org_id}/projects: list, create, read, settings, archive, exchange rates."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import Body, Query, Request
from fastapi.responses import JSONResponse

from shasmi.adapters.db import project_repo
from shasmi.api.routes._http import (
    IDEMPOTENT,
    VERSIONED,
    VERSIONED_RESPONSES,
    Cursor,
    Limit,
    Member,
    On,
    dispatch,
    if_match,
    next_cursor,
    offset_of,
    project_of,
    requires,
    router,
)
from shasmi.api.types import StrictModel
from shasmi.core.problems import ShasmiError
from shasmi.modules import _kit
from shasmi.modules.boq.pricing import NET_COST_FIELDS
from shasmi.modules.boq.schemas import Changes
from shasmi.modules.projects.schemas import (
    DB_TO_WIRE,
    FxRate,
    FxRateCreate,
    FxRateList,
    FxRatePatch,
    Project,
    ProjectCreate,
    ProjectList,
    ProjectPatch,
    rename,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

__all__ = ["one", "routes"]

routes = router("projects")
one = router("projects", "project")
BASE = "/orgs/{org_id}/projects"
ONE = BASE + "/{project_id}"
MERGE = "application/merge-patch+json"


class ProjectCreated(StrictModel):
    """A new project and how many template markups it got."""

    project: Project
    copied_markups: int


class ProjectChanged(StrictModel):
    """A project after a settings change; `changes` when the change repriced it."""

    rev: int
    project: Project
    changes: Changes | None = None


class FxChanged(StrictModel):
    """An exchange rate after a change, and what that did to the price."""

    rev: int
    rate: FxRate | None = None
    changes: Changes


def _version(body: Any) -> Any:
    return body["project"]["version"]


@routes.get(BASE, response_model_exclude_unset=True)  # redacted fields stay absent (RT-07)
@requires("project.read", per="project")
def list_projects(
    uow: Member,
    limit: Limit = 50,
    cursor: Cursor = None,
    include_archived: Annotated[bool, Query()] = False,
) -> ProjectList:
    """Projects you can see, newest first."""
    offset = offset_of(cursor)
    rows = project_repo.project_list(
        uow.session, uow.caller.org_id, limit=limit, offset=offset, archived=include_archived
    )
    items = []
    for row in rows:  # RLS shows visible rows; each is still checked (BILL-only grants see no project row)
        try:
            d = uow.require("project.read", uow.project(row["id"]))
        except ShasmiError:
            continue
        items.append(_kit.dump(Project, rename(row, DB_TO_WIRE), NET_COST_FIELDS, d.field_classes))
    return ProjectList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(rows))})


@routes.post(BASE, status_code=201, openapi_extra=IDEMPOTENT, response_model=ProjectCreated)
def create_project(
    body: ProjectCreate, request: Request, caller: Annotated[Caller, require("project.create", hold=False)]
) -> JSONResponse:
    """Create a project; the org's MASTER project's markups are copied in."""
    return dispatch(request, caller, "project.create", body, On(etag=_version))


@one.get(ONE, response_model=Project)
def get_project(auth: Annotated[Authorized, require("project.read", project="project_id")]) -> JSONResponse:
    """One project. The ETag is its version, for If-Match on edits."""
    row = project_repo.project_get(auth.uow.session, auth.uow.caller.org_id, project_of(auth))
    body = _kit.dump(Project, rename(row or {}, DB_TO_WIRE), NET_COST_FIELDS, auth.decision.field_classes)
    return JSONResponse(body, headers={"ETag": f'"{body["version"]}"', "Cache-Control": "no-store"})


@one.patch(ONE, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=ProjectChanged)
def update_project(
    project_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("project.edit", project="project_id", hold=False)],
    body: Annotated[ProjectPatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change settings (merge patch). Currency or rounding changes reprice the project."""
    on = On(project_id, expected_version=if_match(request), etag=_version)
    return dispatch(request, caller, "project.update", body, on)


@one.post(ONE + "/archive", openapi_extra=IDEMPOTENT, response_model=ProjectChanged)
def archive_project(
    project_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("project.archive", project="project_id", hold=False)],
) -> JSONResponse:
    """Archive a project (projects are never deleted)."""
    return dispatch(request, caller, "project.archive", None, On(project_id, etag=_version))


@one.get(ONE + "/fx-rates")
def list_fx_rates(auth: Annotated[Authorized, require("project.read", project="project_id")]) -> FxRateList:
    """Exchange rates into the project currency."""
    rows = project_repo.fx_list(auth.uow.session, auth.uow.caller.org_id, project_of(auth))
    return FxRateList.model_validate({"rates": _kit.dump_rows(FxRate, rows)})


@one.post(ONE + "/fx-rates", status_code=201, openapi_extra=IDEMPOTENT, response_model=FxChanged)
def create_fx_rate(
    project_id: UUID,
    body: FxRateCreate,
    request: Request,
    caller: Annotated[Caller, require("project.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Add an exchange rate (reprices resources in that currency)."""
    return dispatch(request, caller, "project.fx.create", body, On(project_id))


@routes.patch(
    ONE + "/fx-rates/{fx_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=FxChanged,
)
def update_fx_rate(
    project_id: UUID,
    fx_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("project.edit", project="project_id", hold=False)],
    body: Annotated[FxRatePatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change an exchange rate (merge patch)."""
    on = On(project_id, {"fx_id": fx_id}, if_match(request))
    return dispatch(request, caller, "project.fx.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.delete(
    ONE + "/fx-rates/{fx_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=FxChanged,
)
def delete_fx_rate(
    project_id: UUID,
    fx_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("project.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Remove an exchange rate (refused while a resource still uses that currency)."""
    on = On(project_id, {"fx_id": fx_id}, if_match(request))
    return dispatch(request, caller, "project.fx.delete", None, on)
