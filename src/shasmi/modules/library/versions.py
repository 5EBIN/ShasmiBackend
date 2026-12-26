"""Wire models for library versions and regional price books (track T10 seam)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import Field

from shasmi.api.types import StrictModel

__all__ = [
    "LibraryVersion",
    "LibraryVersionCreate",
    "LibraryVersionList",
    "PriceBook",
    "PriceBookCreate",
    "PriceBookList",
]


class LibraryVersionCreate(StrictModel):
    """Publish the company library as it is now under a label."""

    label: Annotated[str, Field(min_length=1, max_length=60)]
    note: Annotated[str, Field(max_length=2000)] | None = None


class LibraryVersion(LibraryVersionCreate):
    """A published library version."""

    id: UUID
    published_by: UUID
    published_at: datetime


class LibraryVersionList(StrictModel):
    """Library versions, newest first."""

    items: list[LibraryVersion]
    next_cursor: str | None


class PriceBookCreate(StrictModel):
    """A regional price book built on a library version."""

    name: Annotated[str, Field(min_length=1, max_length=80)]
    region: Annotated[str, Field(max_length=60)] | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    library_version_id: UUID | None = None


class PriceBook(PriceBookCreate):
    """A price book."""

    id: UUID
    version: int


class PriceBookList(StrictModel):
    """A page of price books."""

    items: list[PriceBook]
    next_cursor: str | None
