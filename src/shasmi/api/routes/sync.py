"""/v1 sync for desktop-lite (ADR 0004): checkout leases, package upload with receipts, quarantine.

Leases need sync.checkout on the project. An upload is a signed `.shasmi` package from the session's own
registered device; every command in it is authorised again on its own as it replays, so the route itself
only needs a signed-in member. The code underneath is track T5's (shasmi.sync).
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Body, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from shasmi.adapters.sync import repo
from shasmi.api.routes._http import IDEMPOTENT, Member, once, project_of, requires, router
from shasmi.api.types import StrictModel
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules.registry import BUS
from shasmi.platform.http import Authorized, current_caller, require
from shasmi.platform.uow import Caller
from shasmi.sync import checkout, replay
from shasmi.sync.package import MAX_PACKAGE_BYTES

__all__ = ["projects", "routes"]

routes = router("sync")
projects = router("sync", "project")

LEASES = "/orgs/{org_id}/projects/{project_id}/checkouts"
LEASE = LEASES + "/{checkout_id}"


class CheckoutCreate(StrictModel):
    device_id: UUID
    scope_node_id: UUID | None = None


class DeviceRef(StrictModel):
    device_id: UUID


class Lease(StrictModel):
    id: UUID
    project_id: UUID
    device_id: UUID
    scope_node_id: UUID | None = None
    base_rev: int
    base_versions: dict[str, int]
    lease_expires_at: datetime


class Renewed(StrictModel):
    lease_expires_at: datetime


class Released(StrictModel):
    released: bool


class Receipt(StrictModel):
    client_command_id: UUID
    local_seq: int
    outcome: Literal["APPLIED", "CONFLICT", "REJECTED"]
    result: dict[str, Any]


class UploadResult(StrictModel):
    package_sha256: str
    receipts: Annotated[list[Receipt], Field(max_length=50_000)]


class QuarantineEntry(StrictModel):
    id: UUID
    client_command_id: UUID
    command: dict[str, Any]
    reason: str
    received_at: datetime


class Quarantine(StrictModel):
    entries: Annotated[list[QuarantineEntry], Field(max_length=50_000)]


def _json(model: type[StrictModel], value: Any) -> Any:
    return model.model_validate(value, from_attributes=True).model_dump(mode="json")


@projects.post(LEASES, status_code=201, openapi_extra=IDEMPOTENT, response_model=Lease)
def check_out(
    project_id: UUID,
    body: CheckoutCreate,
    request: Request,
    caller: Annotated[Caller, require("sync.checkout", project="project_id", hold=False)],
) -> JSONResponse:
    """Take the offline-editing lease on the project (or a BOQ subtree) for one of your devices."""
    req = checkout.CheckoutRequest(project_id, body.device_id, body.scope_node_id)
    rt = request.app.state.platform.runtime

    def work() -> tuple[int, Any]:
        return 201, _json(Lease, checkout.acquire(rt, caller, req))

    return once(request, caller, body.model_dump(mode="json"), work)


def _own_lease(auth: Authorized, checkout_id: UUID, device_id: UUID) -> None:
    lease = repo.checkout_get(auth.uow.session, auth.uow.caller.org_id, checkout_id)
    if lease is None or lease["project_id"] != project_of(auth) or lease["device_id"] != device_id:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")


@projects.post(LEASE + "/renew", openapi_extra=IDEMPOTENT, response_model=Renewed)
def renew_checkout(
    checkout_id: UUID,
    body: DeviceRef,
    request: Request,
    auth: Annotated[Authorized, require("sync.checkout", project="project_id")],
) -> JSONResponse:
    """Extend a live lease your device holds (capped by its offline grace)."""
    _own_lease(auth, checkout_id, body.device_id)
    rt, caller = request.app.state.platform.runtime, auth.uow.caller

    def work() -> tuple[int, Any]:
        until = checkout.renew(rt, caller, checkout_id=checkout_id, device_id=body.device_id)
        return 200, {"lease_expires_at": until.isoformat()}

    return once(request, caller, body.model_dump(mode="json"), work)


@projects.post(LEASE + "/release", openapi_extra=IDEMPOTENT, response_model=Released)
def release_checkout(
    checkout_id: UUID,
    body: DeviceRef,
    request: Request,
    auth: Annotated[Authorized, require("sync.checkout", project="project_id")],
) -> JSONResponse:
    """Give the lease back after the last upload (releasing twice is fine)."""
    _own_lease(auth, checkout_id, body.device_id)
    rt, caller = request.app.state.platform.runtime, auth.uow.caller

    def work() -> tuple[int, Any]:
        checkout.release(rt, caller, checkout_id=checkout_id, device_id=body.device_id)
        return 200, {"released": True}

    return once(request, caller, body.model_dump(mode="json"), work)


UPLOAD_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "application/octet-stream": {
                "schema": {"type": "string", "format": "binary", "maxLength": MAX_PACKAGE_BYTES},
            }
        },
    },
    "x-max-bytes": MAX_PACKAGE_BYTES,
}


@routes.post(
    "/orgs/{org_id}/sync/packages",
    openapi_extra=IDEMPOTENT | UPLOAD_BODY,
    response_model=UploadResult,
)
@requires("sync.checkout", per="command")
def upload_package(
    package: Annotated[bytes, Body(media_type="application/octet-stream")],
    request: Request,
    caller: Annotated[Caller, Depends(current_caller)],
) -> JSONResponse:
    """Upload a signed `.shasmi` package; returns one receipt per command, in local_seq order.
    The edge caps the body at x-max-bytes; the check here repeats it."""
    if len(package) > MAX_PACKAGE_BYTES:
        raise ShasmiError(ProblemType.VALIDATION, "Sync package is too large")
    rt = request.app.state.platform.runtime

    def work() -> tuple[int, Any]:
        return 200, _json(UploadResult, replay.upload(rt, caller, BUS, package))

    return once(request, caller, {"sha256": hashlib.sha256(package).hexdigest()}, work)


@routes.get("/orgs/{org_id}/devices/{device_id}/quarantine")
@requires("sync.checkout", per="device")
def get_quarantine(device_id: UUID, uow: Member) -> Quarantine:
    """Commands from your device the cloud could not apply, oldest first (Unsynced changes)."""
    d = repo.device_get(uow.session, uow.caller.org_id, device_id)
    if d is None or d["user_id"] != uow.caller.user_id:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    rows = repo.quarantine_list(uow.session, uow.caller.org_id, device_id)
    return Quarantine.model_validate({"entries": rows})
