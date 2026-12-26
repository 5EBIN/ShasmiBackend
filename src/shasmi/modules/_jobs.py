"""Wire models for background jobs: recalculation, import, export, print and template copy.

A route that starts a job answers 202 with the job and a Location header; clients poll the job and, when
it is DONE and made a file, download it from `result.download`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from shasmi.api.types import StrictModel

__all__ = ["Job", "JobKind", "JobResult", "JobStatus"]

JobKind = Literal["RECALC", "IMPORT_PARSE", "IMPORT_APPLY", "EXPORT", "PRINT", "TEMPLATE_COPY", "IPC_PRINT"]
JobStatus = Literal["QUEUED", "RUNNING", "DONE", "FAILED", "CANCELLED"]


class JobResult(StrictModel):
    """The file a finished job made: its name, media type, size and download path."""

    file_name: Annotated[str, Field(max_length=200)]
    media_type: str
    size_bytes: int
    download: str


class Job(StrictModel):
    """A background job. `error` is a plain message (never rates or personal data)."""

    id: UUID
    kind: JobKind
    status: JobStatus
    created_at: datetime
    finished_at: datetime | None = None
    error: str | None = None
    result: JobResult | None = None
