"""Recalculation as a background job: request it (202 and the job), and the worker's handler for RECALC.

Every BOQ command already reprices in its own transaction, so a RECALC job is for figures that moved
without a BOQ command: a library rate, an exchange rate or a rounding policy changed, or an import
landed. The engine prices the whole project in one pass, so naming bills only checks them; the job always
reprices everything, which can only be at least as fresh. A RECALC that is still waiting for its first run
covers a new request, so repeated requests queue one job.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from shasmi.adapters.db import revision_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._jobs import Job as JobBody
from shasmi.modules.boq.pricing import reprice
from shasmi.modules.boq.schemas import RecalcCreate
from shasmi.modules.reports.jobs import file_name_of, media_of
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult
from shasmi.platform.envelope import Command
from shasmi.platform.jobs import Job, JobHandler
from shasmi.platform.uow import UnitOfWork

__all__ = ["JOB_HANDLERS", "RECALC", "job_body", "register"]

RECALC = "RECALC"
PERMISSION = "boq.rate.edit"
FILE_KINDS = frozenset({"EXPORT", "PRINT", "IPC_PRINT"})


def job_body(
    uow: UnitOfWork, project: UUID, job: UUID, size_of: Callable[[str], int] | None = None
) -> dict[str, Any]:
    """A job of this project as the API returns it, or 404.

    `result` names the file an export or print made, only for the person who asked for it (the download
    route serves only them too); `size_of(key)` reads the stored file's size.
    """
    row = revision_repo.job_get(uow.session, uow.caller.org_id, project, job)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    key, by = row.pop("result_key"), row.pop("requested_by")
    if key and size_of and row["status"] == "DONE" and row["kind"] in FILE_KINDS and by == uow.caller.user_id:
        row["result"] = {
            "file_name": file_name_of(key), "media_type": media_of(key), "size_bytes": size_of(key),
            "download": f"/v1/orgs/{uow.caller.org_id}/projects/{project}/jobs/{job}/file",
        }  # fmt: skip
    return JobBody.model_validate(row).model_dump(mode="json")


def _request(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(RecalcCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    pid = project["id"]
    for bill in dict.fromkeys(p.bill_ids):
        r = uow.bill(bill)
        if r.project_id != pid or r.bill_id != bill:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found", "bill_ids must name bills of this project")
    queued = revision_repo.job_open(uow.session, uow.caller.org_id, pid, RECALC)
    if queued is None:
        payload: dict[str, object] = {
            "bill_ids": [str(b) for b in dict.fromkeys(p.bill_ids)],
            "reason": p.reason,
        }
        jid = uow.enqueue(RECALC, payload, project_id=pid)
    else:
        jid = queued["id"]
    detail = {"reason": p.reason, "joined": queued is not None}
    return CommandResult(job_body(uow, pid, jid), 202, "job", jid, detail)


def _run(uow: UnitOfWork, job: Job) -> str | None:
    """Reprice the project; if any figure moved, log it so clients and devices refetch those rows."""
    project = _kit.open_project(uow, job.project_id)
    priced = reprice(uow, project)
    nodes = [UUID(k) for k in (*priced.items, *priced.nodes)]
    resources = [UUID(k) for k in priced.resources]
    if nodes or resources:
        cmd = Command(
            type="boq.recalc.run", version=1, client_command_id=job.id, org_id=job.org_id,
            project_id=project["id"], issued_at=uow.now(), payload={"job_id": str(job.id)},
        )  # fmt: skip
        summary = f"Recalculated ({len(priced.items)} items moved)"
        change = _kit.Change(summary, {"job_id": str(job.id)}, nodes, resources)
        _kit.record_change(uow, cmd, project["id"], change)
    return None


JOB_HANDLERS = {RECALC: JobHandler(PERMISSION, _run)}


def register(bus: CommandBus) -> None:
    """Register the recalculation request."""
    bus.register("boq.recalc.request", 1, permission=PERMISSION, handler=_request)
