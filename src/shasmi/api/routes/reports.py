"""/v1/orgs/{org_id}/projects/{project_id}: spreadsheet import, xlsx/CSV export and PDF print (track S3).

Each runs as a job: the POST answers 202 with the job and a Location header, and the finished file
downloads from the job (only for the person who asked for it: a file carries what their access let it
show). Exports and prints redact what the caller can't read (net cost, margin) exactly as the API does,
every exported cell goes through safe_cell, and print and export totals reconcile to the last decimal.

An upload is the raw file as the request body (application/octet-stream, at most 25 MB, read in chunks
after the permission check). The bytes go to storage under the import's id and the file's SHA-256; the
command carries only the key and the hash, so an Idempotency-Key retry with the same file replays and the
same key with another file is refused (idempotency/key-reused) without touching the first file.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from shasmi.adapters.db import report_repo
from shasmi.api.routes._http import ACCEPTED, IDEMPOTENT, On, dispatch, project_of, router
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules._jobs import Job
from shasmi.modules.reports.commands import ImportUpload
from shasmi.modules.reports.jobs import file_name_of, media_of
from shasmi.modules.reports.schemas import (
    ExportCreate,
    ImportAccepted,
    ImportApply,
    ImportPreview,
    PrintCreate,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

__all__ = ["routes"]

routes = router("reports", "project")
P = "/orgs/{org_id}/projects/{project_id}"
IMPORT = P + "/imports/{import_id}"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_UPLOAD = 25 * 1024 * 1024
_IMPORT_NS = uuid.UUID("6f1c2f1e-4a43-5d2c-9e8a-5a3d1c0b7e21")
_UPLOAD: dict[str, Any] = {
    "x-max-bytes": MAX_UPLOAD,
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    },
}
_FILE: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "The file the job made",
        "content": {
            media: {"schema": {"type": "string", "format": "binary"}}
            for media in (XLSX, "text/csv", "application/pdf")
        },
    }
}
FileName = Annotated[str, Query(min_length=1, max_length=200, pattern=r"^[^/\\]+\.(xlsx|xlsm|csv)$")]


async def _upload(request: Request) -> bytes:
    """The raw request body, refused past MAX_UPLOAD without reading the rest."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/octet-stream":
        raise ShasmiError(ProblemType.VALIDATION, "Send the file as application/octet-stream")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_UPLOAD:
        raise ShasmiError(ProblemType.VALIDATION, "The file is larger than 25 MB")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_UPLOAD:
            raise ShasmiError(ProblemType.VALIDATION, "The file is larger than 25 MB")
        chunks.append(chunk)
    if size == 0:
        raise ShasmiError(ProblemType.VALIDATION, "The file is empty")
    return b"".join(chunks)


def _accepted(response: JSONResponse, caller: Caller, project_id: UUID) -> JSONResponse:
    """Add Location (the job to poll) to a 202."""
    if response.status_code == 202:
        body = json.loads(bytes(response.body))
        job_id = body["job"]["id"] if "job" in body else body["id"]
        response.headers["Location"] = f"/v1/orgs/{caller.org_id}/projects/{project_id}/jobs/{job_id}"
    return response


@routes.post(
    P + "/imports",
    status_code=202,
    openapi_extra=IDEMPOTENT | _UPLOAD,
    responses=ACCEPTED,
    response_model=ImportAccepted,
)
def upload_import(
    project_id: UUID,
    file_name: FileName,
    request: Request,
    caller: Annotated[Caller, require("boq.structure.edit", project="project_id", hold=False)],
    data: Annotated[bytes, Depends(_upload)],
) -> JSONResponse:
    """Upload an xlsx or CSV bill of quantities (raw bytes) and queue it for parsing."""
    key = request.headers.get("idempotency-key")
    if not key:
        raise ShasmiError(ProblemType.VALIDATION, "Idempotency-Key header is required")
    imp = uuid.uuid5(_IMPORT_NS, f"{caller.org_id}:{caller.user_id}:{key}")
    sha = hashlib.sha256(data).hexdigest()
    stored = f"imports/{imp}/{sha}"
    request.app.state.adapters.storage.put(caller.org_id, stored, data, "application/octet-stream")
    body = ImportUpload(file_name=file_name, size_bytes=len(data), sha256=sha, source_key=stored)
    out = dispatch(request, caller, "boq.import.parse", body, On(project_id, {"import_id": imp}))
    return _accepted(out, caller, project_id)


@routes.get(IMPORT)
def get_import(
    import_id: UUID, auth: Annotated[Authorized, require("boq.structure.edit", project="project_id")]
) -> ImportPreview:
    """What the parser found and the column mapping it suggests."""
    uow = auth.uow
    row = report_repo.import_get(uow.session, uow.caller.org_id, project_of(auth), import_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return ImportPreview.model_validate({k: v for k, v in row.items() if k in ImportPreview.model_fields})


@routes.post(
    IMPORT + "/apply", status_code=202, openapi_extra=IDEMPOTENT, responses=ACCEPTED, response_model=Job
)
def apply_import(
    project_id: UUID,
    import_id: UUID,
    body: ImportApply,
    request: Request,
    caller: Annotated[Caller, require("boq.structure.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Apply a parsed sheet to the BOQ with this column mapping (as a job)."""
    out = dispatch(request, caller, "boq.import.apply", body, On(project_id, {"import_id": import_id}))
    return _accepted(out, caller, project_id)


@routes.post(
    P + "/exports", status_code=202, openapi_extra=IDEMPOTENT, responses=ACCEPTED, response_model=Job
)
def request_export(
    project_id: UUID,
    body: ExportCreate,
    request: Request,
    caller: Annotated[Caller, require("project.read", project="project_id", hold=False)],
) -> JSONResponse:
    """Queue an xlsx or CSV export of a report."""
    return _accepted(
        dispatch(request, caller, "report.export.request", body, On(project_id)), caller, project_id
    )


# registry-allow-duplicate: one route per command, as everywhere; the command and body type differ
@routes.post(P + "/prints", status_code=202, openapi_extra=IDEMPOTENT, responses=ACCEPTED, response_model=Job)
def request_print(
    project_id: UUID,
    body: PrintCreate,
    request: Request,
    caller: Annotated[Caller, require("project.read", project="project_id", hold=False)],
) -> JSONResponse:
    """Queue a PDF print of a report."""
    return _accepted(
        dispatch(request, caller, "report.print.request", body, On(project_id)), caller, project_id
    )


@routes.get(P + "/jobs/{job_id}/file", responses=_FILE, response_class=Response)
def download_job_file(
    job_id: UUID,
    request: Request,
    auth: Annotated[Authorized, require("project.read", project="project_id")],
) -> Response:
    """Download the file a finished export or print job made (only its requester can)."""
    uow = auth.uow
    job = report_repo.job_file(uow.session, uow.caller.org_id, project_of(auth), job_id)
    if (
        job is None
        or job["kind"] not in {"EXPORT", "PRINT", "IPC_PRINT"}
        or job["requested_by"] != uow.caller.user_id
    ):
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if job["status"] != "DONE" or not job["result_key"]:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "The file isn't ready", f"the job is {job['status']}")
    key = str(job["result_key"])
    data = request.app.state.adapters.storage.get(uow.caller.org_id, key)
    headers = {
        "Content-Disposition": f'attachment; filename="{file_name_of(key)}"',
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    return Response(data, media_type=media_of(key), headers=headers)
