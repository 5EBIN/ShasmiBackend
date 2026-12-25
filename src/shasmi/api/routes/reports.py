"""/v1/orgs/{org_id}/projects/{project_id}: spreadsheet import, xlsx/CSV export and PDF print (track S3).

Each runs as a job: the POST answers 202 with the job, and the finished file downloads from the job.
Exports and prints redact what the caller can't read (net cost, margin) exactly as the API does, every
exported cell goes through safe_cell, and print and export totals reconcile to the last decimal.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import Query
from fastapi.responses import JSONResponse, Response

from shasmi.api.routes._http import ACCEPTED, IDEMPOTENT, not_built, router, stub
from shasmi.modules._jobs import Job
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


@routes.post(
    P + "/imports",
    status_code=202,
    openapi_extra=stub("S3", IDEMPOTENT | _UPLOAD),
    responses=ACCEPTED,
    response_model=ImportAccepted,
)
def upload_import(
    project_id: UUID,
    file_name: FileName,
    caller: Annotated[Caller, require("boq.structure.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Upload an xlsx or CSV bill of quantities (raw bytes) and queue it for parsing."""
    not_built("boq.import.parse", "S3")


@routes.get(IMPORT, openapi_extra=stub("S3"))
def get_import(
    import_id: UUID, auth: Annotated[Authorized, require("boq.structure.edit", project="project_id")]
) -> ImportPreview:
    """What the parser found and the column mapping it suggests."""
    not_built("import preview", "S3")


@routes.post(
    IMPORT + "/apply",
    status_code=202,
    openapi_extra=stub("S3", IDEMPOTENT),
    responses=ACCEPTED,
    response_model=Job,
)
def apply_import(
    project_id: UUID,
    import_id: UUID,
    body: ImportApply,
    caller: Annotated[Caller, require("boq.structure.edit", project="project_id", hold=False)],
) -> JSONResponse:
    """Apply a parsed sheet to the BOQ with this column mapping (as a job)."""
    not_built("boq.import.apply", "S3")


@routes.post(
    P + "/exports",
    status_code=202,
    openapi_extra=stub("S3", IDEMPOTENT),
    responses=ACCEPTED,
    response_model=Job,
)
def request_export(
    project_id: UUID,
    body: ExportCreate,
    caller: Annotated[Caller, require("project.read", project="project_id", hold=False)],
) -> JSONResponse:
    """Queue an xlsx or CSV export of a report."""
    not_built("report.export.request", "S3")


@routes.post(
    P + "/prints",
    status_code=202,
    openapi_extra=stub("S3", IDEMPOTENT),
    responses=ACCEPTED,
    response_model=Job,
)
def request_print(
    project_id: UUID,
    body: PrintCreate,
    caller: Annotated[Caller, require("project.read", project="project_id", hold=False)],
) -> JSONResponse:
    """Queue a PDF print of a report."""
    not_built("report.print.request", "S3")


@routes.get(P + "/jobs/{job_id}/file", openapi_extra=stub("S3"), responses=_FILE, response_class=Response)
def download_job_file(
    job_id: UUID, auth: Annotated[Authorized, require("project.read", project="project_id")]
) -> Response:
    """Download the file a finished export or print job made."""
    not_built("job file download", "S3")
