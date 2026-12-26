"""/v1/orgs/{org_id}/projects/{project_id}: quantity takeoff from drawings (track T4).

Drawings upload as raw bytes (application/octet-stream, PDF, at most 100 MB, read in chunks after the
permission check) like spreadsheet imports: the bytes go to storage under the file's id and SHA-256, the
command carries only the key, and a job splits the file into sheets. A new revision of a sheet is overlaid
on the one it supersedes as a job, which copies the measurements and flags the ones in changed regions.
Measurements set BOQ quantities only through `apply`, which checks boq.qty.edit. DWG and IFC model files
are a seam: they are kept, not read yet. The viewer is pdf.js (Apache 2.0) in the web app; the server reads
PDFs with PDFium (pypdfium2) and uses no AGPL PDF library.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Body, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from shasmi.adapters.db import report_repo, revision_repo, takeoff_repo
from shasmi.adapters.files.drawings import PdfDrawings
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
from shasmi.modules.reports.jobs import file_name_of, media_of
from shasmi.modules.takeoff import commands as tc
from shasmi.modules.takeoff.jobs import compare_key, counted_totals, regions_wire
from shasmi.modules.takeoff.schemas import (
    ApplyQuantities,
    Legend,
    Measurement,
    MeasurementCreate,
    MeasurementList,
    MeasurementPatch,
    ModelFile,
    ModelList,
    RevisionCompare,
    Sheet,
    SheetList,
    SheetPatch,
    TakeoffJob,
    ToolSets,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller, UnitOfWork

MERGE = "application/merge-patch+json"
__all__ = ["MAX_DRAWING", "routes"]

routes = router("takeoff", "project")
P = "/orgs/{org_id}/projects/{project_id}"
SHEET = P + "/sheets/{sheet_id}"
MEAS = P + "/measurements/{measurement_id}"
PR = "project_id"
EDIT = "takeoff.edit"
MAX_DRAWING = 100 * 1024 * 1024
_NS = uuid.UUID("2b0d7c1e-58f4-5a9b-8d3e-7c2a4e9f1b60")
_UPLOAD: dict[str, Any] = {
    "x-max-bytes": MAX_DRAWING,
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    },
}
_BINARY = {"schema": {"type": "string", "format": "binary"}}
_PDF: dict[int | str, dict[str, Any]] = {
    200: {"description": "The drawing file", "content": {"application/pdf": _BINARY}}
}
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_FILE: dict[int | str, dict[str, Any]] = {
    200: {"description": "The export file", "content": {_XLSX: _BINARY, "text/csv": _BINARY}}
}
PdfName = Annotated[str, Query(min_length=1, max_length=200, pattern=r"^[^/\\]+\.pdf$")]
ModelName = Annotated[str, Query(min_length=1, max_length=200, pattern=r"^[^/\\]+\.(dwg|ifc)$")]
_NO_STORE = {"Cache-Control": "no-store"}


async def _body(request: Request) -> bytes:
    """The raw request body, refused past MAX_DRAWING without reading the rest."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/octet-stream":
        raise ShasmiError(ProblemType.VALIDATION, "Send the file as application/octet-stream")
    declared = request.headers.get("content-length", "")
    too_big = ShasmiError(ProblemType.VALIDATION, "The file is larger than 100 MB")
    if declared.isdigit() and int(declared) > MAX_DRAWING:
        raise too_big
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_DRAWING:
            raise too_big
        chunks.append(chunk)
    if size == 0:
        raise ShasmiError(ProblemType.VALIDATION, "The file is empty")
    return b"".join(chunks)


def _store(
    request: Request, caller: Caller, folder: str, file_name: str, data: bytes
) -> tuple[UUID, tc.FileUpload]:
    """Put an upload in storage under an id fixed by the Idempotency-Key, so a retry replays."""
    key = request.headers.get("idempotency-key")
    if not key:
        raise ShasmiError(ProblemType.VALIDATION, "Idempotency-Key header is required")
    fid = uuid.uuid5(_NS, f"{caller.org_id}:{caller.user_id}:{folder}:{key}")
    sha = hashlib.sha256(data).hexdigest()
    stored = f"{folder}/{fid}/{sha}"
    request.app.state.adapters.storage.put(caller.org_id, stored, data, "application/octet-stream")
    return fid, tc.FileUpload(file_name=file_name, size_bytes=len(data), sha256=sha, source_key=stored)


def _located(response: JSONResponse, caller: Caller, project_id: UUID) -> JSONResponse:
    """Add Location (the job to poll) to a 202."""
    if response.status_code == 202:
        job_id = json.loads(bytes(response.body))["id"]
        response.headers["Location"] = f"/v1/orgs/{caller.org_id}/projects/{project_id}/jobs/{job_id}"
    return response


def _pid(request: Request) -> UUID:
    """The {project_id} path parameter (the router validates it as a UUID)."""
    return UUID(str(request.path_params["project_id"]))


def _version(body: Any) -> Any:
    return body.get("version")


def _sheet_of(auth: Authorized, sheet_id: UUID) -> dict[str, Any]:
    uow = auth.uow
    row = takeoff_repo.sheet_get(uow.session, uow.caller.org_id, project_of(auth), sheet_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return row


# ---- drawings and sheets --------------------------------------------------------------------------
@routes.post(
    P + "/drawings",
    status_code=202,
    openapi_extra=IDEMPOTENT | _UPLOAD,
    responses=ACCEPTED,
    response_model=TakeoffJob,
)
def upload_drawing(
    file_name: PdfName,
    request: Request,
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
    data: Annotated[bytes, Depends(_body)],
) -> JSONResponse:
    """Upload a PDF drawing set (raw bytes); a job splits it into sheets."""
    project_id = _pid(request)
    fid, body = _store(request, caller, "drawings", file_name, data)
    out = dispatch(request, caller, "takeoff.drawing.upload", body, On(project_id, {"file_id": fid}))
    return _located(out, caller, project_id)


@routes.get(P + "/sheets")
def list_sheets(
    auth: Annotated[Authorized, require("project.read", project=PR)], limit: Limit = 50, cursor: Cursor = None
) -> SheetList:
    """The project's drawing sheets (latest revision of each first)."""
    offset = offset_of(cursor)
    items = tc.sheet_list_body(auth.uow, project_of(auth), offset, limit)
    return SheetList.model_validate({"items": items, "next_cursor": next_cursor(offset, limit, len(items))})


@routes.get(SHEET, response_model=Sheet)
def get_sheet(
    sheet_id: UUID, auth: Annotated[Authorized, require("project.read", project=PR)]
) -> JSONResponse:
    """One sheet with its viewports. The ETag is its version."""
    body = tc.sheet_body(auth.uow, project_of(auth), sheet_id)
    return JSONResponse(body, headers={"ETag": f'"{body["version"]}"'} | _NO_STORE)


@routes.get(SHEET + "/file", responses=_PDF, response_class=Response)
def get_sheet_file(
    sheet_id: UUID, request: Request, auth: Annotated[Authorized, require("project.read", project=PR)]
) -> Response:
    """The PDF the sheet is a page of (page_no says which), for the viewer."""
    row = _sheet_of(auth, sheet_id)
    data = request.app.state.adapters.storage.get(auth.uow.caller.org_id, str(row["storage_key"]))
    headers = {"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff"} | _NO_STORE
    return Response(data, media_type="application/pdf", headers=headers)


@routes.patch(SHEET, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Sheet)
def patch_sheet(
    sheet_id: UUID,
    request: Request,
    body: Annotated[SheetPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
) -> JSONResponse:
    """Renumber a sheet or set its viewports and calibrated scales."""
    project_id = _pid(request)
    on = On(project_id, {"sheet_id": sheet_id}, if_match(request), _version)
    return dispatch(request, caller, "takeoff.sheet.update", body, on)


@routes.post(
    SHEET + "/revisions",
    status_code=202,
    openapi_extra=IDEMPOTENT | _UPLOAD,
    responses=ACCEPTED,
    response_model=TakeoffJob,
)
def upload_sheet_revision(
    sheet_id: UUID,
    file_name: PdfName,
    request: Request,
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
    data: Annotated[bytes, Depends(_body)],
) -> JSONResponse:
    """Upload a new revision of a sheet; a job overlays it on the old one and flags measurements to review."""
    project_id = _pid(request)
    fid, body = _store(request, caller, "drawings", file_name, data)
    on = On(project_id, {"sheet_id": sheet_id, "file_id": fid})
    return _located(dispatch(request, caller, "takeoff.sheet.revise", body, on), caller, project_id)


@routes.get(SHEET + "/compare")
def compare_sheet(
    sheet_id: UUID,
    request: Request,
    auth: Annotated[Authorized, require("project.read", project=PR)],
    against: Annotated[UUID | None, Query(description="Defaults to the sheet it supersedes")] = None,
) -> RevisionCompare:
    """The revision overlay: removed and added regions, and measurements re-matched or still unreviewed."""
    sheet = _sheet_of(auth, sheet_id)
    other_id = against or sheet["supersedes_id"]
    if other_id is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "This sheet has no earlier revision")
    other = _sheet_of(auth, other_id)
    storage, org = request.app.state.adapters.storage, auth.uow.caller.org_id
    try:
        return RevisionCompare.model_validate_json(storage.get(org, compare_key(sheet_id, other_id)))
    except ShasmiError:
        pass  # not stored (another pair than the job overlaid): work the regions out now
    removed, added = PdfDrawings().diff(
        storage.get(org, str(other["storage_key"])),
        int(other["page_no"]),
        storage.get(org, str(sheet["storage_key"])),
        int(sheet["page_no"]),
    )
    return RevisionCompare.model_validate(
        {
            "sheet_id": sheet_id,
            "against": other_id,
            "removed_regions": regions_wire(removed),
            "added_regions": regions_wire(added),
            "unreviewed": [],
            "rematched": [],
        }
    )


# ---- measurements ---------------------------------------------------------------------------------
@routes.post(SHEET + "/measurements", status_code=201, openapi_extra=IDEMPOTENT, response_model=Measurement)
def create_measurement(
    sheet_id: UUID,
    body: MeasurementCreate,
    request: Request,
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
) -> JSONResponse:
    """Measure on a sheet (count, length, area, volume by depth, wall area, with cutouts)."""
    project_id = _pid(request)
    on = On(project_id, {"sheet_id": sheet_id}, etag=_version)
    return dispatch(request, caller, "takeoff.measurement.create", body, on)


@routes.get(P + "/measurements")
def list_measurements(
    auth: Annotated[Authorized, require("project.read", project=PR)],
    sheet_id: Annotated[UUID | None, Query()] = None,
    review_state: Annotated[Literal["CONFIRMED", "UNREVIEWED", "REMATCHED"] | None, Query()] = None,
    limit: Limit = 200,
    cursor: Cursor = None,
) -> MeasurementList:
    """Measurements, by sheet or review state."""
    uow, offset = auth.uow, offset_of(cursor)
    where = {"org": uow.caller.org_id, "project": project_of(auth), "sheet": sheet_id, "state": review_state}
    rows = takeoff_repo.markup_list(uow.session, where, offset, limit)
    items = [tc.measurement_body(r) for r in rows]
    return MeasurementList.model_validate(
        {"items": items, "next_cursor": next_cursor(offset, limit, len(rows))}
    )


# registry-allow-duplicate: route glue, one per operation; the command differs
@routes.patch(MEAS, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Measurement)
def patch_measurement(
    measurement_id: UUID,
    request: Request,
    body: Annotated[MeasurementPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
) -> JSONResponse:
    """Change, relink or confirm a measurement."""
    project_id = _pid(request)
    on = On(project_id, {"measurement_id": measurement_id}, if_match(request), _version)
    return dispatch(request, caller, "takeoff.measurement.update", body, on)


@routes.delete(MEAS, openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=Measurement)
def delete_measurement(
    measurement_id: UUID,
    request: Request,
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
) -> JSONResponse:
    """Remove a measurement."""
    project_id = _pid(request)
    on = On(project_id, {"measurement_id": measurement_id}, if_match(request))
    return dispatch(request, caller, "takeoff.measurement.delete", None, on)


@routes.post(P + "/measurements/apply", openapi_extra=IDEMPOTENT, response_model=TakeoffJob)
def apply_measurements(
    body: ApplyQuantities,
    request: Request,
    caller: Annotated[Caller, require("boq.qty.edit", project=PR, hold=False)],
) -> JSONResponse:
    """Set the linked BOQ items' quantities from their measurements (queued; poll the job)."""
    project_id = _pid(request)
    return dispatch(request, caller, "takeoff.quantities.apply", body, On(project_id))


@routes.get(P + "/takeoff/legend")
def get_legend(auth: Annotated[Authorized, require("project.read", project=PR)]) -> Legend:
    """The live legend: measured totals by BOQ item or label, on current sheets (deductions negative)."""
    uow = auth.uow
    rows = counted_totals(takeoff_repo.markups_counted(uow.session, uow.caller.org_id, project_of(auth)))
    return Legend.model_validate({"rows": rows})


@routes.post(
    P + "/takeoff/exports",
    status_code=202,
    openapi_extra=IDEMPOTENT,
    responses=ACCEPTED,
    response_model=TakeoffJob,
)
def export_measurements(
    request: Request,
    caller: Annotated[Caller, require("project.read", project=PR, hold=False)],
    format: Annotated[Literal["xlsx", "csv"], Query()] = "xlsx",
) -> JSONResponse:
    """Queue an xlsx or CSV export of every measurement."""
    project_id = _pid(request)
    out = dispatch(request, caller, "takeoff.export", tc.ExportAsk(format=format), On(project_id))
    return _located(out, caller, project_id)


@routes.get(P + "/takeoff/jobs/{job_id}")
def get_takeoff_job(
    job_id: UUID, request: Request, auth: Annotated[Authorized, require("project.read", project=PR)]
) -> TakeoffJob:
    """One takeoff job of this project; a finished export names its file (only for its requester)."""
    uow, project = auth.uow, project_of(auth)
    row = revision_repo.job_get(uow.session, uow.caller.org_id, project, job_id)
    if row is None or not str(row["kind"]).startswith("TAKEOFF_"):
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    key, by = row.pop("result_key"), row.pop("requested_by")
    if key and row["status"] == "DONE" and row["kind"] == "TAKEOFF_EXPORT" and by == uow.caller.user_id:
        row["result"] = {
            "file_name": file_name_of(key),
            "media_type": media_of(key),
            "size_bytes": len(request.app.state.adapters.storage.get(uow.caller.org_id, str(key))),
            "download": f"/v1/orgs/{uow.caller.org_id}/projects/{project}/takeoff/exports/{job_id}/file",
        }
    return TakeoffJob.model_validate({k: v for k, v in row.items() if k in TakeoffJob.model_fields})


@routes.get(P + "/takeoff/exports/{job_id}/file", responses=_FILE, response_class=Response)
def download_export(
    job_id: UUID, request: Request, auth: Annotated[Authorized, require("project.read", project=PR)]
) -> Response:
    """Download a finished takeoff export (only its requester can)."""
    uow = auth.uow
    job = report_repo.job_file(uow.session, uow.caller.org_id, project_of(auth), job_id)
    if job is None or job["kind"] != "TAKEOFF_EXPORT" or job["requested_by"] != uow.caller.user_id:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if job["status"] != "DONE" or not job["result_key"]:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "The file isn't ready", f"the job is {job['status']}")
    key = str(job["result_key"])
    headers = {
        "Content-Disposition": f'attachment; filename="{file_name_of(key)}"',
        "X-Content-Type-Options": "nosniff",
    } | _NO_STORE
    data = request.app.state.adapters.storage.get(uow.caller.org_id, key)
    return Response(data, media_type=media_of(key), headers=headers)


# ---- tool sets and models -------------------------------------------------------------------------
def _toolsets(uow: UnitOfWork, project: UUID) -> JSONResponse:
    rows, version = takeoff_repo.toolsets_get(uow.session, uow.caller.org_id, project)
    return JSONResponse(tc.toolsets_body(rows), headers={"ETag": f'"{version}"'} | _NO_STORE)


@routes.get(P + "/takeoff/tool-sets", response_model=ToolSets)
def get_tool_sets(auth: Annotated[Authorized, require("project.read", project=PR)]) -> JSONResponse:
    """The project's saved measuring tool sets. The ETag is their version ("1" before the first save)."""
    return _toolsets(auth.uow, project_of(auth))


@routes.put(
    P + "/takeoff/tool-sets", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=ToolSets
)
def set_tool_sets(
    body: ToolSets,
    request: Request,
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
) -> JSONResponse:
    """Replace the project's saved tool sets."""
    project_id = _pid(request)
    on = On(project_id, expected_version=if_match(request))
    out = dispatch(request, caller, "takeoff.toolsets.set", body, on)
    if out.status_code < 300:
        with UnitOfWork(request.app.state.platform.runtime, caller) as uow:
            out.headers["ETag"] = _toolsets(uow, project_id).headers["ETag"]
    return out


@routes.post(P + "/models", status_code=201, openapi_extra=IDEMPOTENT | _UPLOAD, response_model=ModelFile)
def upload_model(
    file_name: ModelName,
    request: Request,
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
    data: Annotated[bytes, Depends(_body)],
) -> JSONResponse:
    """Keep a DWG or IFC model file for a later reader (seam)."""
    project_id = _pid(request)
    mid, body = _store(request, caller, "models", file_name, data)
    return dispatch(request, caller, "takeoff.model.upload", body, On(project_id, {"model_id": mid}))


@routes.get(P + "/models")
def list_models(
    auth: Annotated[Authorized, require("project.read", project=PR)], limit: Limit = 50, cursor: Cursor = None
) -> ModelList:
    """The project's model files (seam)."""
    uow, offset = auth.uow, offset_of(cursor)
    rows = takeoff_repo.model_list(uow.session, uow.caller.org_id, project_of(auth), offset, limit)
    return ModelList.model_validate({"items": rows, "next_cursor": next_cursor(offset, limit, len(rows))})
