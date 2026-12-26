"""Library versions and regional price books (track T10 seam): wire models and their commands."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import Field

from shasmi.adapters.db import depth_repo
from shasmi.api.types import StrictModel
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = [
    "LibraryVersion",
    "LibraryVersionCreate",
    "LibraryVersionList",
    "PriceBook",
    "PriceBookCreate",
    "PriceBookList",
    "register",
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


# ---- commands (seam) --------------------------------------------------------------------------------
# A published version records a label for the company library as it is now; capturing the library's rows
# into a snapshot (library_versions.snapshot_id) and pricing a project from a version or a regional price
# book come later. Both are CRITICAL (library.rate.approve), like approving a library rate.


def _publish(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(LibraryVersionCreate, cmd)
    s, org = uow.session, uow.caller.org_id
    vid, at = new_id(), uow.now()
    row = p.model_dump() | {"id": vid, "org": org, "user": uow.caller.user_id, "at": at}
    if not depth_repo.library_version_insert(s, row):
        raise ShasmiError(ProblemType.VALIDATION, "This library version label is already used", p.label)
    body = p.model_dump(mode="json") | {
        "id": str(vid),
        "published_by": str(uow.caller.user_id),
        "published_at": at.isoformat(),
    }
    return CommandResult(
        LibraryVersion.model_validate(body).model_dump(mode="json"), 201, "library_version", vid
    )


def _create_book(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(PriceBookCreate, cmd)
    s, org = uow.session, uow.caller.org_id
    if p.library_version_id is not None and not depth_repo.library_version_exists(
        s, org, p.library_version_id
    ):
        raise ShasmiError(ProblemType.VALIDATION, "library_version_id is not a published library version")
    bid = new_id()
    if not depth_repo.price_book_insert(s, p.model_dump() | {"id": bid, "org": org}):
        raise ShasmiError(ProblemType.VALIDATION, "This price book name is already used", p.name)
    body = PriceBook.model_validate(p.model_dump() | {"id": bid, "version": 1}).model_dump(mode="json")
    return CommandResult(body, 201, "price_book", bid)


# registry-allow-duplicate: each module registers its own commands
def register(bus: CommandBus) -> None:
    """Register the library version and price book commands (seams)."""
    bus.register("library.version.publish", 1, permission="library.rate.approve", handler=_publish)
    bus.register("library.price_book.create", 1, permission="library.rate.approve", handler=_create_book)
