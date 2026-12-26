"""/v1/orgs/{org_id}/projects/{project_id}: alternative estimates and the deep revision compare (track T1).

Sprint 3 T0 contract: every route has its final shape and permission check and answers 501 until T1
builds it. Compare reads need only project.read; net cost and margin are left out without
cost.net.read / margin.read, as in every BOQ read.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import Body, Query
from fastapi.responses import JSONResponse

from shasmi.api.routes._http import (
    ACCEPTED,
    IDEMPOTENT,
    VERSIONED,
    VERSIONED_RESPONSES,
    Cursor,
    Limit,
    not_built,
    router,
    stub,
)
from shasmi.modules._jobs import Job
from shasmi.modules.revisions.options import (
    CompareExport,
    CompareQuery,
    CompareReport,
    OptionChange,
    OptionCreate,
    OptionList,
    OptionPatch,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

MERGE = "application/merge-patch+json"
__all__ = ["routes"]

routes = router("revisions", "project")
P = "/orgs/{org_id}/projects/{project_id}"
OPT = P + "/options/{option_id}"


@routes.post(
    P + "/options", status_code=201, openapi_extra=stub("T1", IDEMPOTENT), response_model=OptionChange
)
def create_option(
    body: OptionCreate,
    caller: Annotated[Caller, require("estimate.prepare", project="project_id", hold=False)],
) -> JSONResponse:
    """Start an alternative estimate inside this tender."""
    not_built("estimate.option.create", "T1")


@routes.get(P + "/options", openapi_extra=stub("T1"))
def list_options(
    auth: Annotated[Authorized, require("project.read", project="project_id")],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> OptionList:
    """Every alternative estimate of the tender, by number."""
    not_built("estimate option list", "T1")


@routes.patch(
    OPT, openapi_extra=stub("T1", VERSIONED), responses=VERSIONED_RESPONSES, response_model=OptionChange
)
def patch_option(
    option_id: UUID,
    body: Annotated[OptionPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require("estimate.prepare", project="project_id", hold=False)],
) -> JSONResponse:
    """Rename, select as the tendered option, or discard an alternative estimate."""
    not_built("estimate.option.update", "T1")


@routes.get(P + "/revisions/{revision_id}/compare", openapi_extra=stub("T1"))
def compare_revision(
    revision_id: UUID,
    q: Annotated[CompareQuery, Query()],
    auth: Annotated[Authorized, require("project.read", project="project_id")],
) -> CompareReport:
    """Compare two revisions or options: BOQ lines, rate build-ups or resources, with the total explained."""
    not_built("revision compare", "T1")


@routes.post(
    P + "/revisions/{revision_id}/compare/exports",
    status_code=202,
    openapi_extra=stub("T1", IDEMPOTENT),
    responses=ACCEPTED,
    response_model=Job,
)
def export_compare(
    revision_id: UUID,
    body: CompareExport,
    caller: Annotated[Caller, require("project.read", project="project_id", hold=False)],
) -> JSONResponse:
    """Queue the variance report of a compare as an xlsx, CSV or PDF file."""
    not_built("revision.compare.export", "T1")
