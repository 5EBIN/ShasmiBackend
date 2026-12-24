"""Helpers every module's command handlers share.

`open_project` locks the project row first, so commands on one project run one after another and the
reprice inside each sees a stable estimate. `record_change` appends the change log row (change_events,
rev = next number per project) that sync and undo read, and marks a pending estimate-lock request
stale: any edit after submission means the approver would sign off something else.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError

from shasmi.adapters.db import approval_repo, project_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz.fields import redact
from shasmi.platform.envelope import Command
from shasmi.platform.uow import UnitOfWork

TARGET = "target"

__all__ = ["TARGET", "Change", "dump", "dump_rows", "open_project", "parse", "record_change", "uuid_of"]


def parse[M: BaseModel](model: type[M], cmd: Command) -> M:
    """Validate a command payload (without its `target` ids). The submitted values are never echoed (BK7)."""
    try:
        return model.model_validate({k: v for k, v in cmd.payload.items() if k != TARGET})
    except ValidationError:
        raise ShasmiError(ProblemType.VALIDATION, "Command payload is not valid", cmd.type) from None


def uuid_of(cmd: Command, key: str) -> UUID:
    """An id the command targets (the route copies path ids into payload["target"])."""
    try:
        return UUID(str(cmd.payload[TARGET][key]))
    except (KeyError, TypeError, ValueError):
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found") from None


def open_project(uow: UnitOfWork, project_id: UUID | None, *, editing: bool = True) -> dict[str, Any]:
    """Lock and return the project row; 404 when hidden, 409 when archived or (for edits) locked."""
    if project_id is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    row = project_repo.project_lock(uow.session, uow.caller.org_id, project_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if row["archived_at"] is not None:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This project is archived")
    if editing and row["locked_at"] is not None:
        raise ShasmiError(
            ProblemType.CONFLICT_LOCKED, "This estimate is locked", "release the estimate lock to change it"
        )
    return row


@dataclass(frozen=True, slots=True)
class Change:
    """One change log entry: a one-line summary, the before image, and the nodes and resources touched."""

    summary: str
    inverse: Mapping[str, Any]
    nodes: Sequence[UUID] = ()
    resources: Sequence[UUID] = ()


def record_change(uow: UnitOfWork, cmd: Command, project_id: UUID, change: Change) -> int:
    """Append the change event for this command and return its rev."""
    s, c = uow.session, uow.caller
    rev = project_repo.change_next_rev(s, c.org_id, project_id)
    project_repo.change_insert(
        s,
        {"org": c.org_id, "project": project_id, "rev": rev, "user": c.user_id, "at": uow.now(),
         "command": cmd.model_dump(mode="json"), "inverse": dict(change.inverse),
         "summary": change.summary[:200],
         "device": cmd.origin_device_id, "ccid": cmd.client_command_id, "seq": cmd.local_seq,
         "base_rev": cmd.base_rev},
        change.nodes,
        change.resources,
    )  # fmt: skip
    approval_repo.mark_pending_stale(s, c.org_id, project_id)
    return rev


def dump(
    model: type[BaseModel],
    row: Mapping[str, Any],
    classes: Mapping[str, str] | None = None,
    allowed: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """A DB row as the response model's JSON, without the fields whose class the caller lacks (RT-07)."""
    fields = model.model_fields
    data = model.model_validate({k: v for k, v in row.items() if k in fields}).model_dump(mode="json")
    return redact(data, classes or {}, allowed)


def dump_rows(
    model: type[BaseModel],
    rows: Iterable[Mapping[str, Any]],
    classes: Mapping[str, str] | None = None,
    allowed: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """dump() for many rows."""
    return [dump(model, r, classes, allowed) for r in rows]
