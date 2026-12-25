"""Wire models for exports (xlsx, CSV), prints (PDF) and spreadsheet import into the BOQ."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import StrictModel
from shasmi.modules._jobs import Job

__all__ = [
    "ColumnMap",
    "ExportCreate",
    "ImportAccepted",
    "ImportApply",
    "ImportIssue",
    "ImportPreview",
    "ImportSheet",
    "PrintCreate",
]

Bills = Annotated[list[UUID], Field(max_length=200)]
Column = Annotated[str, Field(min_length=1, max_length=60)]
Report = Literal["BOQ", "PRICED_BOQ", "RESOURCE_SUMMARY", "RATE_ANALYSIS", "TENDER_SUMMARY"]


class ExportCreate(StrictModel):
    """Export a report as xlsx or CSV, for the whole project (no bill_ids) or some bills. Every cell goes
    through safe_cell, and totals reconcile with the print to the last decimal."""

    report: Report
    format: Literal["XLSX", "CSV"]
    bill_ids: Bills = Field(default_factory=list)


class PrintCreate(StrictModel):
    """Print a report as PDF (through RenderPort). NORMAL prints the bills as priced; ADVANCED adds the
    build-ups; the layout's totals reconcile with the export to the last decimal."""

    report: Report
    layout: Literal["NORMAL", "ADVANCED"] = "NORMAL"
    paper: Literal["A4", "A3"] = "A4"
    orientation: Literal["PORTRAIT", "LANDSCAPE"] = "PORTRAIT"
    bill_ids: Bills = Field(default_factory=list)


class ImportAccepted(StrictModel):
    """The uploaded file and the job that parses it; read the preview when the job is DONE."""

    import_id: UUID
    job: Job


class ImportSheet(StrictModel):
    """A sheet found in the file: its name, row count and header columns."""

    name: str
    rows: int
    columns: list[str]


class ColumnMap(StrictModel):
    """Which BOQ field a file column fills."""

    column: Column
    field: Literal["REF", "DESCRIPTION", "UNIT", "QTY", "RATE", "AMOUNT", "LEVEL", "NOTE", "IGNORE"]


class ImportIssue(StrictModel):
    """A problem found while parsing: where and what (no cell values that hold rates)."""

    sheet: str
    row: int
    column: str | None
    message: str


class ImportPreview(StrictModel):
    """What the parser found and the column mapping it suggests."""

    id: UUID
    status: Literal["PARSING", "READY", "FAILED", "APPLIED"]
    file_name: str
    sheets: list[ImportSheet]
    mapping: list[ColumnMap]
    issues: list[ImportIssue]


class ImportApply(StrictModel):
    """Apply a parsed sheet with this mapping, into a new bill or under an existing one."""

    sheet: Annotated[str, Field(min_length=1, max_length=100)]
    mapping: Annotated[list[ColumnMap], Field(min_length=1, max_length=50)]
    into_bill_id: UUID | None = None
    header_row: Annotated[int, Field(ge=1, le=1000)] = 1
