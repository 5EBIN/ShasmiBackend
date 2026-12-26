"""Wire models for quantity takeoff (track T4): drawing sheets, viewports, measurements, revisions.

Coordinates are normalised to the sheet (0 to 1 on each axis), so they survive a re-render at another
resolution. A measurement's quantity comes from its geometry, the viewport scale and depth or height, and
flows into the BOQ item it is linked to through the command bus, never by the viewer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import Factor, Qty, Ratio, StrictModel
from shasmi.modules._jobs import JobResult, JobStatus

__all__ = [
    "ApplyQuantities",
    "Calibration",
    "Legend",
    "LegendRow",
    "Measurement",
    "MeasurementCreate",
    "MeasurementList",
    "MeasurementPatch",
    "ModelFile",
    "ModelList",
    "Point",
    "RevisionCompare",
    "Sheet",
    "SheetList",
    "SheetPatch",
    "TakeoffJob",
    "ToolSet",
    "ToolSets",
    "Viewport",
]

Geometry = Literal["COUNT", "LINEAR", "POLYLENGTH", "PERIMETER", "AREA", "VOLUME", "WALL_AREA"]
Unit = Annotated[str, Field(min_length=1, max_length=10)]


class Point(StrictModel):
    """A point on the sheet in normalised coordinates (decimal strings from 0 to 1)."""

    x: Ratio
    y: Ratio


class Calibration(StrictModel):
    """Two points on the sheet a known distance apart (in the viewport's unit); the server sets the scale."""

    a: Point
    b: Point
    length: Qty


class Viewport(StrictModel):
    """A scaled area of a sheet; a sheet can have several (plan, section, detail).

    `scale` is drawing units per page width. Send it, or a `calibration`, or a drawing `ratio` (1:ratio,
    with unit m, cm, mm, ft or in) and the server works the scale out; responses carry only the scale.
    """

    id: UUID | None = None
    name: Annotated[str, Field(min_length=1, max_length=60)]
    corners: Annotated[list[Point], Field(min_length=2, max_length=2)]
    scale: Factor | None = None
    unit: Unit | None = None
    calibration: Calibration | None = None
    ratio: Factor | None = None


class Sheet(StrictModel):
    """A drawing sheet (one page of an uploaded PDF) and its revision chain."""

    id: UUID
    sheet_no: str
    rev_no: str | None = None
    page_no: int
    supersedes_id: UUID | None = None
    viewports: list[Viewport]
    measurement_count: int
    unreviewed_count: int
    version: int
    file_name: str | None = None
    page_width: Factor | None = None
    page_height: Factor | None = None
    superseded_by_id: UUID | None = None


class SheetList(StrictModel):
    """A page of sheets."""

    items: list[Sheet]
    next_cursor: str | None


class SheetPatch(StrictModel):
    """Rename, renumber or set the viewports and their calibrated scales."""

    sheet_no: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    rev_no: Annotated[str, Field(max_length=20)] | None = None
    viewports: Annotated[list[Viewport], Field(max_length=20)] = Field(default_factory=list)


class MeasurementCreate(StrictModel):
    """A measurement on a sheet. Cutouts are areas taken off an AREA or WALL_AREA."""

    geometry: Geometry
    points: Annotated[list[Point], Field(min_length=1, max_length=5000)]
    cutouts: Annotated[list[Annotated[list[Point], Field(max_length=1000)]], Field(max_length=100)] = Field(
        default_factory=list
    )
    viewport_id: UUID | None = None
    boq_item_id: UUID | None = None
    label: Annotated[str, Field(max_length=120)] | None = None
    depth: Qty | None = None
    height: Qty | None = None
    deduct: bool = False


class MeasurementPatch(StrictModel):
    """Change a measurement, relink it, or confirm it after a drawing revision."""

    points: Annotated[list[Point], Field(min_length=1, max_length=5000)] = Field(default_factory=list)
    cutouts: Annotated[list[Annotated[list[Point], Field(max_length=1000)]], Field(max_length=100)] = Field(
        default_factory=list
    )
    boq_item_id: UUID | None = None
    label: Annotated[str, Field(max_length=120)] | None = None
    depth: Qty | None = None
    height: Qty | None = None
    review_state: Literal["CONFIRMED", "UNREVIEWED", "REMATCHED"] | None = None


class Measurement(StrictModel):
    """A measurement with its computed quantity."""

    id: UUID
    sheet_id: UUID
    geometry: Geometry
    points: list[Point]
    cutouts: list[list[Point]]
    viewport_id: UUID | None = None
    boq_item_id: UUID | None = None
    label: str | None = None
    depth: Qty | None = None
    height: Qty | None = None
    deduct: bool
    qty: Qty | None = None
    unit: str | None = None
    review_state: Literal["CONFIRMED", "UNREVIEWED", "REMATCHED"]
    version: int


class MeasurementList(StrictModel):
    """A page of measurements."""

    items: list[Measurement]
    next_cursor: str | None


class ApplyQuantities(StrictModel):
    """Set the linked BOQ items' quantities from their measurements (all linked items when empty)."""

    item_ids: Annotated[list[UUID], Field(max_length=5000)] = Field(default_factory=list)


class LegendRow(StrictModel):
    """One row of the live legend: a BOQ item or label and its measured total."""

    boq_item_id: UUID | None = None
    label: str | None = None
    geometry: Geometry
    qty: Qty
    unit: str | None = None
    count: int


class Legend(StrictModel):
    """The project's live takeoff legend."""

    rows: list[LegendRow]


class RevisionCompare(StrictModel):
    """A new sheet revision against the one it supersedes: changed regions and measurements to review."""

    sheet_id: UUID
    against: UUID
    removed_regions: list[list[Point]]
    added_regions: list[list[Point]]
    unreviewed: list[UUID]
    rematched: list[UUID]


class ToolSet(StrictModel):
    """A saved measuring tool (name, kind, colour, default depth or height)."""

    name: Annotated[str, Field(min_length=1, max_length=60)]
    geometry: Geometry
    colour: Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
    depth: Qty | None = None
    height: Qty | None = None


class ToolSets(StrictModel):
    """The project's saved tool sets, by name."""

    sets: Annotated[dict[str, Annotated[list[ToolSet], Field(max_length=50)]], Field(max_length=100)]


class ModelFile(StrictModel):
    """A DWG or IFC model kept for a later reader (seam)."""

    id: UUID
    kind: Literal["DWG", "IFC"]
    file_name: str
    size_bytes: int
    status: Literal["STORED", "PROCESSING", "READY", "FAILED"]
    created_at: datetime


class ModelList(StrictModel):
    """The project's model files."""

    items: list[ModelFile]
    next_cursor: str | None


class TakeoffJob(StrictModel):
    """A takeoff background job (split a drawing set, overlay a revision, apply quantities, export).

    Poll it at /takeoff/jobs/{job_id}; a finished export names its file in `result`.
    """

    id: UUID
    kind: Literal["TAKEOFF_SPLIT", "TAKEOFF_REVISE", "TAKEOFF_APPLY", "TAKEOFF_EXPORT"]
    status: JobStatus
    created_at: datetime
    finished_at: datetime | None = None
    error: str | None = None
    result: JobResult | None = None
