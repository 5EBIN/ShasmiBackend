"""/v1/orgs/{org_id}/projects/{project_id}: the BOQ tree, item quantity and pricing, markups, revisions,
recalculation and the jobs that run them.

Node routes check BOQ keys on the bill that holds the node, so a BILL grant is enough; a node that
belongs to another project than the one in the path is 404 (BOLA, C24).
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import Body, Request
from fastapi.responses import JSONResponse

from shasmi.adapters.db import boq_repo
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
    not_built,
    offset_of,
    project_of,
    router,
    stub,
)
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._jobs import Job
from shasmi.modules.boq.commands import NODE_FIELDS
from shasmi.modules.boq.schemas import (
    BillCreate,
    Markup,
    MarkupChange,
    MarkupCreate,
    MarkupList,
    MarkupPatch,
    Node,
    NodeChange,
    NodeCreate,
    NodeList,
    NodeMove,
    NodePatch,
    PricingPatch,
    QtyPatch,
    RecalcCreate,
)
from shasmi.modules.revisions.schemas import (
    DeltaList,
    Revision,
    RevisionChange,
    RevisionCreate,
    RevisionList,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

__all__ = ["routes"]

routes = router("boq", "project")
P = "/orgs/{org_id}/projects/{project_id}"
NODE = P + "/nodes/{node_id}"
ITEM = P + "/items/{node_id}"
REV = P + "/revisions/{revision_id}"
MERGE = "application/merge-patch+json"


def _node_version(body: Any) -> Any:
    return body["node"]["version"] if body.get("node") else None


def _rule_version(body: Any) -> Any:
    return body["rule"]["version"] if body.get("rule") else None


@routes.get(P + "/boq", response_model_exclude_unset=True)  # redacted fields stay absent (RT-07)
def list_boq(
    auth: Annotated[Authorized, require("project.read", project="project_id")],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> NodeList:
    """The BOQ in tree order (depth first, siblings by sort key), one page at a time."""
    offset = offset_of(cursor)
    uow = auth.uow
    rows = boq_repo.node_tree(uow.session, uow.caller.org_id, project_of(auth), limit=limit, offset=offset)
    items = _kit.dump_rows(Node, rows, NODE_FIELDS, auth.decision.field_classes)
    return NodeList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(rows))})


@routes.get(NODE, response_model=Node)
def get_node(
    project_id: UUID, node_id: UUID, auth: Annotated[Authorized, require("project.read", bill="node_id")]
) -> JSONResponse:
    """One node with its split plug rates. The ETag is its version."""
    if project_of(auth) != project_id:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    row = boq_repo.node_get(auth.uow.session, auth.uow.caller.org_id, project_id, node_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    body = _kit.dump(Node, row, NODE_FIELDS, auth.decision.field_classes)
    return JSONResponse(body, headers={"ETag": f'"{body["version"]}"', "Cache-Control": "no-store"})


@routes.post(P + "/bills", status_code=201, openapi_extra=IDEMPOTENT, response_model=NodeChange)
def create_bill(
    project_id: UUID,
    body: BillCreate,
    request: Request,
    caller: Annotated[Caller, require("boq.structure.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Add a bill."""
    return dispatch(request, caller, "boq.bill.create", body, On(project_id, etag=_node_version))


@routes.post(NODE + "/children", status_code=201, openapi_extra=IDEMPOTENT, response_model=NodeChange)
def create_child(
    project_id: UUID,
    node_id: UUID,
    body: NodeCreate,
    request: Request,
    caller: Annotated[Caller, require("boq.structure.edit", bill="node_id", hold=False)],
) -> JSONResponse:
    """Add a level, sub-level, item or note under this node."""
    on = On(project_id, {"parent_id": node_id}, etag=_node_version)
    return dispatch(request, caller, "boq.node.create", body, on)


@routes.patch(NODE, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=NodeChange)
def update_node(
    project_id: UUID,
    node_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("boq.structure.edit", bill="node_id", hold=False)],
    body: Annotated[NodePatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change wording, unit or an item's status (merge patch)."""
    on = On(project_id, {"node_id": node_id}, if_match(request), _node_version)
    return dispatch(request, caller, "boq.node.update", body, on)


@routes.post(NODE + "/move", openapi_extra=IDEMPOTENT, response_model=NodeChange)
def move_node(
    project_id: UUID,
    node_id: UUID,
    body: NodeMove,
    request: Request,
    caller: Annotated[Caller, require("boq.structure.edit", bill="node_id", hold=False)],
) -> JSONResponse:
    """Move a node (and everything under it) to another parent or position."""
    return dispatch(
        request, caller, "boq.node.move", body, On(project_id, {"node_id": node_id}, etag=_node_version)
    )


@routes.delete(NODE, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=NodeChange)
def delete_node(
    project_id: UUID,
    node_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("boq.structure.edit", bill="node_id", hold=False)],
) -> JSONResponse:
    """Remove a node, everything under it and the markups scoped to them."""
    return dispatch(
        request, caller, "boq.node.delete", None, On(project_id, {"node_id": node_id}, if_match(request))
    )


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    ITEM + "/quantity", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=NodeChange
)
def set_quantity(
    project_id: UUID,
    node_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("boq.qty.edit", bill="node_id", hold=False)],
    body: Annotated[QtyPatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change an item's quantity."""
    on = On(project_id, {"node_id": node_id}, if_match(request), _node_version)
    return dispatch(request, caller, "boq.item.qty", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    ITEM + "/pricing", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=NodeChange
)
def set_pricing(
    project_id: UUID,
    node_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("boq.rate.edit", bill="node_id", hold=False)],
    body: Annotated[PricingPatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change how an item is priced (merge patch)."""
    on = On(project_id, {"node_id": node_id}, if_match(request), _node_version)
    return dispatch(request, caller, "boq.item.pricing", body, on)


@routes.get(P + "/markups")
def list_markups(auth: Annotated[Authorized, require("margin.read", project="project_id")]) -> MarkupList:
    """The markup schedule."""
    rows = boq_repo.markup_list(auth.uow.session, auth.uow.caller.org_id, project_of(auth))
    return MarkupList.model_validate({"rules": _kit.dump_rows(Markup, rows)})


@routes.post(P + "/markups", status_code=201, openapi_extra=IDEMPOTENT, response_model=MarkupChange)
def create_markup(
    project_id: UUID,
    body: MarkupCreate,
    request: Request,
    caller: Annotated[Caller, require("markup.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Add a markup rule."""
    return dispatch(request, caller, "boq.markup.create", body, On(project_id, etag=_rule_version))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    P + "/markups/{rule_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=MarkupChange,
)
def update_markup(
    project_id: UUID,
    rule_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("markup.edit", project="project_id", hold=False)],
    body: Annotated[MarkupPatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change a markup rule (merge patch)."""
    on = On(project_id, {"rule_id": rule_id}, if_match(request), _rule_version)
    return dispatch(request, caller, "boq.markup.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.delete(
    P + "/markups/{rule_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=MarkupChange,
)
def delete_markup(
    project_id: UUID,
    rule_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("markup.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Remove a markup rule."""
    return dispatch(
        request, caller, "boq.markup.delete", None, On(project_id, {"rule_id": rule_id}, if_match(request))
    )


# Sprint 2 S0 contract: S1 builds these handlers (revision snapshot, revision diff, recalculation jobs).


@routes.post(
    P + "/revisions", status_code=201, openapi_extra=stub("S1", IDEMPOTENT), response_model=RevisionChange
)
def create_revision(
    project_id: UUID,
    body: RevisionCreate,
    caller: Annotated[Caller, require("estimate.prepare", project="project_id", hold=False)],
) -> JSONResponse:
    """Freeze the BOQ as a labelled revision (a snapshot with its tender totals)."""
    not_built("revision.snapshot.create", "S1")


@routes.get(P + "/revisions", openapi_extra=stub("S1"))
def list_revisions(
    auth: Annotated[Authorized, require("project.read", project="project_id")],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> RevisionList:
    """The project's revisions, newest first."""
    not_built("revision list", "S1")


@routes.get(REV, openapi_extra=stub("S1"))
def get_revision(
    revision_id: UUID, auth: Annotated[Authorized, require("project.read", project="project_id")]
) -> Revision:
    """One revision."""
    not_built("revision read", "S1")


@routes.get(REV + "/diff", openapi_extra=stub("S1"))
def diff_revision(
    revision_id: UUID,
    against: UUID,
    auth: Annotated[Authorized, require("project.read", project="project_id")],
    limit: Limit = 200,
    cursor: Cursor = None,
) -> DeltaList:
    """What changed between this revision and `against` (another revision of the same project)."""
    not_built("revision diff", "S1")


@routes.post(
    P + "/recalculations",
    status_code=202,
    openapi_extra=stub("S1", IDEMPOTENT),
    responses=ACCEPTED,
    response_model=Job,
)
def request_recalculation(
    project_id: UUID,
    body: RecalcCreate,
    caller: Annotated[Caller, require("boq.rate.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Queue a full recalculation of the project (or some bills) on the job worker."""
    not_built("boq.recalc.request", "S1")


@routes.get(P + "/jobs/{job_id}", openapi_extra=stub("S1"))
def get_job(job_id: UUID, auth: Annotated[Authorized, require("project.read", project="project_id")]) -> Job:
    """One job of this project (recalculation, import, export, print or template copy)."""
    not_built("job status", "S1")
