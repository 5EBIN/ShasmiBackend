"""/v1/orgs/{org_id}/projects/{project_id}: approval requests and the estimate (tender) lock.

Requesting needs estimate.prepare; approving, rejecting and releasing need estimate.lock, a CRITICAL key, so
a multi-factor (aal2) session. A locked estimate refuses every pricing and structure edit until released.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse

from shasmi.adapters.db import approval_repo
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
from shasmi.modules import _kit
from shasmi.modules.approvals.commands import approval_body
from shasmi.modules.approvals.schemas import (
    Approval,
    ApprovalChange,
    ApprovalList,
    ApprovalRequested,
    Decide,
    LockChange,
    Reason,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

__all__ = ["routes"]

routes = router("approvals", "project")

ONE = "/orgs/{org_id}/projects/{project_id}"
APPROVAL = ONE + "/approvals/{approval_id}"


@routes.get(ONE + "/approvals")
def list_approvals(
    auth: Annotated[Authorized, require("project.read", project="project_id")],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> ApprovalList:
    """The project's approval requests, newest first."""
    offset = offset_of(cursor)
    uow = auth.uow
    rows = approval_repo.approval_list(
        uow.session, uow.caller.org_id, project_of(auth), limit=limit, offset=offset
    )
    items = _kit.dump_rows(Approval, rows)
    return ApprovalList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(rows))})


@routes.get(APPROVAL)
def get_approval(
    approval_id: UUID, auth: Annotated[Authorized, require("project.read", project="project_id")]
) -> Approval:
    """One approval request."""
    return Approval.model_validate(approval_body(auth.uow, project_of(auth), approval_id))


@routes.post(
    ONE + "/estimate-lock", status_code=201, openapi_extra=IDEMPOTENT, response_model=ApprovalRequested
)
def request_estimate_lock(
    project_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("estimate.prepare", project="project_id", hold=False)],
) -> JSONResponse:
    """Ask for the estimate to be locked at its current revision and gross total."""
    return dispatch(request, caller, "approval.lock.request", None, On(project_id))


@routes.post(APPROVAL + "/approve", openapi_extra=IDEMPOTENT, response_model=ApprovalChange)
def approve_request(
    project_id: UUID,
    approval_id: UUID,
    body: Decide,
    request: Request,
    caller: Annotated[Caller, require("estimate.lock", project="project_id", hold=False)],
) -> JSONResponse:
    """Approve the lock request; the estimate is locked."""
    on = On(project_id, {"approval_id": approval_id})
    return dispatch(request, caller, "approval.lock.approve", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(APPROVAL + "/reject", openapi_extra=IDEMPOTENT, response_model=ApprovalChange)
def reject_request(
    project_id: UUID,
    approval_id: UUID,
    body: Reason,
    request: Request,
    caller: Annotated[Caller, require("estimate.lock", project="project_id", hold=False)],
) -> JSONResponse:
    """Reject the lock request, with a reason."""
    on = On(project_id, {"approval_id": approval_id})
    return dispatch(request, caller, "approval.lock.reject", body, on)


@routes.post(ONE + "/estimate-lock/release", openapi_extra=IDEMPOTENT, response_model=LockChange)
def release_estimate_lock(
    project_id: UUID,
    body: Reason,
    request: Request,
    caller: Annotated[Caller, require("estimate.lock", project="project_id", hold=False)],
) -> JSONResponse:
    """Unlock the estimate for changes, with a reason (audited)."""
    return dispatch(request, caller, "approval.lock.release", body, On(project_id))
