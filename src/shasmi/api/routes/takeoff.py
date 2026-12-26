"""/v1/orgs/{org_id}/projects/{project_id}: quantity takeoff from drawings (track T4).

Sprint 3 T0 contract: every route has its final shape and permission check and answers 501 until T4
builds it. Drawings upload as raw bytes (application/octet-stream, PDF, at most 100 MB) like spreadsheet
imports; a new revision of a sheet is compared with the one it supersedes as a job. Measurements set BOQ
quantities only through `apply`, which checks boq.qty.edit. DWG and IFC model files are a seam: they are
kept, not read yet. The viewer is pdf.js (Apache 2.0) in the web app; no AGPL PDF library is used here.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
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
    ToolSets,
)
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

MERGE = "application/merge-patch+json"
__all__ = ["MAX_DRAWING", "routes"]

routes = router("takeoff", "project")
P = "/orgs/{org_id}/projects/{project_id}"
SHEET = P + "/sheets/{sheet_id}"
MEAS = P + "/measurements/{measurement_id}"
T4 = "T4"
PR = "project_id"
EDIT = "takeoff.edit"
MAX_DRAWING = 100 * 1024 * 1024
_UPLOAD: dict[str, Any] = {
    "x-max-bytes": MAX_DRAWING,
    "requestBody": {
        "required": True,
        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
    },
}
PdfName = Annotated[str, Query(min_length=1, max_length=200, pattern=r"^[^/\\]+\.pdf$")]
ModelName = Annotated[str, Query(min_length=1, max_length=200, pattern=r"^[^/\\]+\.(dwg|ifc)$")]


@routes.post(
    P + "/drawings",
    status_code=202,
    openapi_extra=stub(T4, IDEMPOTENT | _UPLOAD),
    responses=ACCEPTED,
    response_model=Job,
)
def upload_drawing(
    file_name: PdfName, caller: Annotated[Caller, require(EDIT, project=PR, hold=False)]
) -> JSONResponse:
    """Upload a PDF drawing set (raw bytes); a job splits it into sheets."""
    not_built("takeoff.drawing.upload", T4)


@routes.get(P + "/sheets", openapi_extra=stub(T4))
def list_sheets(
    auth: Annotated[Authorized, require("project.read", project=PR)], limit: Limit = 50, cursor: Cursor = None
) -> SheetList:
    """The project's drawing sheets (latest revision of each first)."""
    not_built("sheet list", T4)


@routes.get(SHEET, openapi_extra=stub(T4))
def get_sheet(sheet_id: UUID, auth: Annotated[Authorized, require("project.read", project=PR)]) -> Sheet:
    """One sheet with its viewports."""
    not_built("sheet read", T4)


@routes.patch(SHEET, openapi_extra=stub(T4, VERSIONED), responses=VERSIONED_RESPONSES, response_model=Sheet)
def patch_sheet(
    sheet_id: UUID,
    body: Annotated[SheetPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
) -> JSONResponse:
    """Renumber a sheet or set its viewports and calibrated scales."""
    not_built("takeoff.sheet.update", T4)


@routes.post(
    SHEET + "/revisions",
    status_code=202,
    openapi_extra=stub(T4, IDEMPOTENT | _UPLOAD),
    responses=ACCEPTED,
    response_model=Job,
)
def upload_sheet_revision(
    sheet_id: UUID, file_name: PdfName, caller: Annotated[Caller, require(EDIT, project=PR, hold=False)]
) -> JSONResponse:
    """Upload a new revision of a sheet; a job overlays it on the old one and flags measurements to review."""
    not_built("takeoff.sheet.revise", T4)


@routes.get(SHEET + "/compare", openapi_extra=stub(T4))
def compare_sheet(
    sheet_id: UUID,
    auth: Annotated[Authorized, require("project.read", project=PR)],
    against: Annotated[UUID | None, Query(description="Defaults to the sheet it supersedes")] = None,
) -> RevisionCompare:
    """The revision overlay: removed and added regions, and measurements re-matched or still unreviewed."""
    not_built("sheet compare", T4)


@routes.post(
    SHEET + "/measurements", status_code=201, openapi_extra=stub(T4, IDEMPOTENT), response_model=Measurement
)
def create_measurement(
    sheet_id: UUID, body: MeasurementCreate, caller: Annotated[Caller, require(EDIT, project=PR, hold=False)]
) -> JSONResponse:
    """Measure on a sheet (count, length, area, volume by depth, wall area, with cutouts)."""
    not_built("takeoff.measurement.create", T4)


@routes.get(P + "/measurements", openapi_extra=stub(T4))
def list_measurements(
    auth: Annotated[Authorized, require("project.read", project=PR)],
    sheet_id: Annotated[UUID | None, Query()] = None,
    review_state: Annotated[Literal["CONFIRMED", "UNREVIEWED", "REMATCHED"] | None, Query()] = None,
    limit: Limit = 200,
    cursor: Cursor = None,
) -> MeasurementList:
    """Measurements, by sheet or review state."""
    not_built("measurement list", T4)


@routes.patch(
    MEAS, openapi_extra=stub(T4, VERSIONED), responses=VERSIONED_RESPONSES, response_model=Measurement
)
def patch_measurement(
    measurement_id: UUID,
    body: Annotated[MeasurementPatch, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(EDIT, project=PR, hold=False)],
) -> JSONResponse:
    """Change, relink or confirm a measurement."""
    not_built("takeoff.measurement.update", T4)


@routes.delete(
    MEAS, openapi_extra=stub(T4, VERSIONED), responses=VERSIONED_RESPONSES, response_model=Measurement
)
def delete_measurement(
    measurement_id: UUID, caller: Annotated[Caller, require(EDIT, project=PR, hold=False)]
) -> JSONResponse:
    """Remove a measurement."""
    not_built("takeoff.measurement.delete", T4)


@routes.post(P + "/measurements/apply", openapi_extra=stub(T4, IDEMPOTENT), response_model=Job)
def apply_measurements(
    body: ApplyQuantities, caller: Annotated[Caller, require("boq.qty.edit", project=PR, hold=False)]
) -> JSONResponse:
    """Set the linked BOQ items' quantities from their measurements."""
    not_built("takeoff.quantities.apply", T4)


@routes.get(P + "/takeoff/legend", openapi_extra=stub(T4))
def get_legend(auth: Annotated[Authorized, require("project.read", project=PR)]) -> Legend:
    """The live legend: measured totals by BOQ item or label."""
    not_built("takeoff legend", T4)


@routes.post(
    P + "/takeoff/exports",
    status_code=202,
    openapi_extra=stub(T4, IDEMPOTENT),
    responses=ACCEPTED,
    response_model=Job,
)
def export_measurements(
    caller: Annotated[Caller, require("project.read", project=PR, hold=False)],
    format: Annotated[Literal["xlsx", "csv"], Query()] = "xlsx",
) -> JSONResponse:
    """Queue an xlsx or CSV export of every measurement."""
    not_built("takeoff.export", T4)


@routes.get(P + "/takeoff/tool-sets", openapi_extra=stub(T4))
def get_tool_sets(auth: Annotated[Authorized, require("project.read", project=PR)]) -> ToolSets:
    """The project's saved measuring tool sets."""
    not_built("tool set list", T4)


@routes.put(
    P + "/takeoff/tool-sets",
    openapi_extra=stub(T4, VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=ToolSets,
)
def set_tool_sets(
    body: ToolSets, caller: Annotated[Caller, require(EDIT, project=PR, hold=False)]
) -> JSONResponse:
    """Replace the project's saved tool sets."""
    not_built("takeoff.toolsets.set", T4)


@routes.post(
    P + "/models", status_code=201, openapi_extra=stub(T4, IDEMPOTENT | _UPLOAD), response_model=ModelFile
)
def upload_model(
    file_name: ModelName, caller: Annotated[Caller, require(EDIT, project=PR, hold=False)]
) -> JSONResponse:
    """Keep a DWG or IFC model file for a later reader (seam)."""
    not_built("takeoff.model.upload", T4)


@routes.get(P + "/models", openapi_extra=stub(T4))
def list_models(
    auth: Annotated[Authorized, require("project.read", project=PR)], limit: Limit = 50, cursor: Cursor = None
) -> ModelList:
    """The project's model files (seam)."""
    not_built("model list", T4)
