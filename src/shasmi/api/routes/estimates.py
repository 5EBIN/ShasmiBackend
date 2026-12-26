"""/v1/orgs/{org_id}/projects/{project_id}: alternative estimates and the deep revision compare (track T1).

Sprint 3 T0 fixed the contract and T1 built it. Compare reads need only project.read; net cost is left
out without cost.net.read, as in every BOQ read.
"""

from __future__ import annotations

import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import Body, Query, Request
from fastapi.responses import JSONResponse

from shasmi.adapters.db import project_repo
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
from shasmi.modules._jobs import Job
from shasmi.modules.revisions.alternatives import compare, option_page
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


def _option_version(body: Any) -> Any:
    return body["option"]["version"] if body.get("option") else None


@routes.post(P + "/options", status_code=201, openapi_extra=IDEMPOTENT, response_model=OptionChange)
def create_option(
    project_id: UUID,
    body: OptionCreate,
    request: Request,
    caller: Annotated[Caller, require("estimate.prepare", project="project_id", hold=False)],
) -> JSONResponse:
    """Start an alternative estimate inside this tender."""
    return dispatch(request, caller, "estimate.option.create", body, On(project_id, etag=_option_version))


@routes.get(P + "/options", response_model_exclude_unset=True)
def list_options(
    auth: Annotated[Authorized, require("project.read", project="project_id")],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> OptionList:
    """Every alternative estimate of the tender, by number."""
    offset = offset_of(cursor)
    items = option_page(auth.uow, project_of(auth), auth.decision.field_classes, limit=limit, offset=offset)
    return OptionList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(items))})


@routes.patch(OPT, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=OptionChange)
def patch_option(
    project_id: UUID,
    option_id: UUID,
    body: Annotated[OptionPatch, Body(media_type=MERGE)],
    request: Request,
    caller: Annotated[Caller, require("estimate.prepare", project="project_id", hold=False)],
) -> JSONResponse:
    """Rename, select as the tendered option, or discard an alternative estimate."""
    on = On(project_id, {"option_id": option_id}, if_match(request), _option_version)
    return dispatch(request, caller, "estimate.option.update", body, on)


@routes.get(P + "/revisions/{revision_id}/compare", response_model_exclude_unset=True)
def compare_revision(
    revision_id: UUID,
    q: Annotated[CompareQuery, Query()],
    auth: Annotated[Authorized, require("project.read", project="project_id")],
) -> CompareReport:
    """Compare two revisions or options: BOQ lines, rate build-ups or resources, with the total explained.

    The revision or option in the path is the new side and `against` the old one: old_* values come from
    `against`, and by_cause adds up exactly to base_total - against_total.
    """
    uow, pid = auth.uow, project_of(auth)
    project = project_repo.project_get(uow.session, uow.caller.org_id, pid)
    if project is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    cmp, base_total, against_total = compare(
        uow, project, (revision_id, q.against), q.scope, auth.decision.field_classes
    )
    offset = offset_of(q.cursor)
    page = cmp.lines[offset : offset + q.limit]
    more = next_cursor(offset, q.limit, len(page)) if offset + len(page) < len(cmp.lines) else None
    return CompareReport.model_validate(
        {"base": revision_id, "against": q.against, "scope": q.scope, "base_total": base_total,
         "against_total": against_total, "by_cause": cmp.by_cause, "items": page,
         "next_cursor": more}
    )  # fmt: skip


@routes.post(
    P + "/revisions/{revision_id}/compare/exports",
    status_code=202,
    openapi_extra=IDEMPOTENT,
    responses=ACCEPTED,
    response_model=Job,
)
def export_compare(
    project_id: UUID,
    revision_id: UUID,
    body: CompareExport,
    request: Request,
    caller: Annotated[Caller, require("project.read", project="project_id", hold=False)],
) -> JSONResponse:
    """Queue the variance report of a compare as an xlsx, CSV or PDF file."""
    reply = dispatch(
        request, caller, "revision.compare.export", body, On(project_id, {"revision_id": revision_id})
    )
    if reply.status_code == 202:
        job = json.loads(bytes(reply.body))
        reply.headers["Location"] = f"/v1/orgs/{caller.org_id}/projects/{project_id}/jobs/{job['id']}"
    return reply
