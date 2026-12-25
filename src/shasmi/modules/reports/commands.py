"""Commands that start import, export and print jobs.

Each command checks what it can up front (the project is open, the bills exist, the caller may see what
the report shows, an import is ready), writes its row and queues its job in the command's own
transaction, and answers 202 with the job. The work itself runs in shasmi.modules.reports.jobs, which
checks the permission again at run time.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from pydantic import Field

from shasmi.adapters.db import boq_repo, report_repo
from shasmi.api.types import StrictModel
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules.reports.build import NEEDS_NET_COST
from shasmi.modules.reports.schemas import ExportCreate, ImportApply, PrintCreate
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult
from shasmi.platform.envelope import Command
from shasmi.platform.uow import UnitOfWork

__all__ = ["COMMANDS", "ImportUpload", "job_body", "register"]

COMMANDS = ("boq.import.parse", "boq.import.apply", "report.export.request", "report.print.request")
_FIELD_KEYS = {"QTY": "boq.qty.edit", "RATE": "boq.rate.edit"}


class ImportUpload(StrictModel):
    """boq.import.parse payload: the stored upload (the bytes are in storage, never in the command)."""

    file_name: Annotated[str, Field(min_length=1, max_length=200)]
    size_bytes: Annotated[int, Field(ge=1, le=25 * 1024 * 1024)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    source_key: Annotated[str, Field(max_length=300)]


def job_body(uow: UnitOfWork, job_id: UUID, kind: str) -> dict[str, Any]:
    """The Job wire model for a job queued in this transaction."""
    return {"id": str(job_id), "kind": kind, "status": "QUEUED", "created_at": uow.now().isoformat(),
            "finished_at": None, "error": None, "result": None}  # fmt: skip


def _check_bills(uow: UnitOfWork, project: UUID, bills: list[str]) -> None:
    for b in bills:
        row = boq_repo.node_get(uow.session, uow.caller.org_id, project, UUID(b))
        if row is None or row["node_type"] != "BILL":
            raise ShasmiError(ProblemType.VALIDATION, "A bill to print is not a live bill of this project")


def _parse(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(ImportUpload, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    imp = _kit.uuid_of(cmd, "import_id")
    row = p.model_dump() | {"id": imp, "org": uow.caller.org_id, "project": project["id"]}
    report_repo.import_insert(uow.session, row | {"by": uow.caller.user_id, "at": uow.now()})
    job = uow.enqueue("IMPORT_PARSE", {"import_id": str(imp)}, project_id=project["id"])
    body = {"import_id": str(imp), "job": job_body(uow, job, "IMPORT_PARSE")}
    return CommandResult(body, 202, "boq_import", imp, {"bytes": p.size_bytes})


def _apply(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    body = _kit.parse(ImportApply, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    imp_id = _kit.uuid_of(cmd, "import_id")
    imp = report_repo.import_lock(uow.session, uow.caller.org_id, project["id"], imp_id)
    if imp is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if imp["status"] != "READY":
        raise ShasmiError(
            ProblemType.CONFLICT_LOCKED, "This import can't be applied", f"it is {imp['status']}"
        )
    if body.sheet not in {s["name"] for s in imp["sheets"]}:
        raise ShasmiError(ProblemType.VALIDATION, "No such sheet in this file")
    fields = [m.field for m in body.mapping if m.field != "IGNORE"]
    if "DESCRIPTION" not in fields or len(fields) != len(set(fields)):
        raise ShasmiError(ProblemType.VALIDATION, "Map one column to DESCRIPTION and each field at most once")
    resource = uow.project(project["id"])
    for field, key in _FIELD_KEYS.items():
        if field in fields:
            uow.require(key, resource, write=True)
    if body.into_bill_id is not None:
        _check_bills(uow, project["id"], [str(body.into_bill_id)])
    payload = body.model_dump(mode="json") | {
        "import_id": str(imp_id),
        "command": cmd.model_dump(mode="json"),
    }
    job = uow.enqueue("IMPORT_APPLY", payload, project_id=project["id"])
    return CommandResult(job_body(uow, job, "IMPORT_APPLY"), 202, "boq_import", imp_id, {"sheet": body.sheet})


def _report(uow: UnitOfWork, cmd: Command, d: Decision, kind: str) -> CommandResult:
    body: ExportCreate | PrintCreate = (
        _kit.parse(ExportCreate, cmd) if kind == "EXPORT" else _kit.parse(PrintCreate, cmd)
    )
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    advanced = getattr(body, "layout", "NORMAL") == "ADVANCED"
    if (body.report in NEEDS_NET_COST or advanced) and "NET_COST" not in d.field_classes:
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "This report shows net cost", "it needs cost.net.read")
    payload = body.model_dump(mode="json")
    _check_bills(uow, project["id"], payload["bill_ids"])
    job = uow.enqueue(kind, payload, project_id=project["id"])
    return CommandResult(job_body(uow, job, kind), 202, "job", job, {"report": body.report})


def _export(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _report(uow, cmd, d, "EXPORT")


def _print(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _report(uow, cmd, d, "PRINT")


# registry-allow-duplicate: every module's register() has this shape; the commands differ
def register(bus: CommandBus) -> None:
    """Register the import, export and print commands."""
    bus.register("boq.import.parse", 1, permission="boq.structure.edit", handler=_parse)
    bus.register("boq.import.apply", 1, permission="boq.structure.edit", handler=_apply)
    bus.register("report.export.request", 1, permission="project.read", handler=_export)
    bus.register("report.print.request", 1, permission="project.read", handler=_print)
