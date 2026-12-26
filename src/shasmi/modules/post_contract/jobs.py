"""IPC print job (Sprint 3 T3): the payment certificate as a PDF or xlsx file, from the same figures the
API shows (stored totals once certified, live before)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from shasmi.adapters.db import project_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules.boq.pricing import policy_of
from shasmi.modules.post_contract.commands import ipc_body, ipc_report_rows
from shasmi.modules.reports.jobs import MEDIA
from shasmi.platform.jobs import Job, JobHandler
from shasmi.platform.uow import UnitOfWork
from shasmi.ports import protocols
from shasmi.ports.documents import Column, Report, Row

__all__ = ["handlers"]


def _print(adapters: Any) -> Callable[[UnitOfWork, Job], str | None]:
    storage: protocols.StoragePort = adapters.storage

    def work(uow: UnitOfWork, job: Job) -> str | None:
        project = (
            project_repo.project_get(uow.session, uow.caller.org_id, job.project_id)
            if job.project_id
            else None
        )
        if project is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        uow.require("finance.read", uow.project(project["id"]))
        body = ipc_body(uow, project, UUID(str(job.payload["ipc_id"])))
        rows = tuple(Row("ITEM", (label, amount)) for label, amount in ipc_report_rows(body))
        report = Report(
            f"{project['code']} interim payment certificate {body['period_no']}",
            f"{project['name']}, cut-off {body['cutoff_date']}, {body['status'].lower()}",
            (
                Column("Item", "TEXT", 4),
                Column(f"Amount ({project['currency']})", "AMOUNT", 2, policy_of(project).amount_dp),
            ),
            rows,
        )
        if job.payload.get("format") == "XLSX":
            data, ext = adapters.export.write_xlsx(report), "xlsx"
        else:
            ctx = {"report": report, "paper": "A4", "orientation": "PORTRAIT"}
            data, ext = adapters.render.render_pdf("NORMAL", ctx), "pdf"
        key = f"jobs/{job.id}/{project['code']}-ipc-{body['period_no']}.{ext}".replace(" ", "-")
        storage.put(uow.caller.org_id, key, data, MEDIA[ext])
        return key

    return work


# registry-allow-duplicate: every module's handlers() has this shape; the job kinds differ
def handlers(adapters: Any) -> dict[str, JobHandler]:
    """The post-contract job kinds, wired to the profile's adapters (storage, render, export)."""
    return {"IPC_PRINT": JobHandler("finance.read", _print(adapters))}
