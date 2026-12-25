"""Copy the company template (the org's MASTER project) into a project, as a background job.

The command (project.edit on the target) queues a TEMPLATE_COPY job and answers 202 with it. The job runs
as the requester (RLS and the project.edit re-check apply at run time) and, in one savepoint, copies the
library's resources and recipes by code (existing codes kept unless `overwrite`; copies are marked rate
source MASTER), the exchange rates the target lacks, and the project-wide markup rules by label with
their compound switch; then it reprices and logs one change. Any failure leaves the project untouched.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo, library_repo, project_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.pricing import reprice
from shasmi.modules.library.copy import How, Side, copy_resources
from shasmi.modules.library.schemas import TemplateApply
from shasmi.platform import jobs
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["JOBS", "KIND", "job_body", "register"]

KIND = "TEMPLATE_COPY"
_MARKUP_KEYS = ("kind", "value", "category", "sort_order", "compound")


def job_body(jid: UUID, at: datetime) -> dict[str, Any]:
    """A just-queued job as the API returns it."""
    return {"id": str(jid), "kind": KIND, "status": "QUEUED", "created_at": at.isoformat()}


def _master(uow: UnitOfWork, target: UUID) -> dict[str, Any]:
    row = library_repo.master_project(uow.session, uow.caller.org_id)
    if row is None:
        raise ShasmiError(
            ProblemType.VALIDATION, "There is no company template you can read", "create a MASTER project"
        )
    if row["id"] == target:
        raise ShasmiError(ProblemType.VALIDATION, "This project is the company template")
    return row


def _apply(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(TemplateApply, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    _master(uow, project["id"])
    jid = uow.enqueue(KIND, p.model_dump(mode="json"), project_id=project["id"])
    return CommandResult(job_body(jid, uow.now()), 202, "job", jid, p.model_dump(mode="json"))


def _markups(uow: UnitOfWork, master: UUID, target: UUID, overwrite: bool) -> int:
    s, org = uow.session, uow.caller.org_id
    have = {m["label"]: m for m in boq_repo.markup_list(s, org, target) if m["scope_node_id"] is None}
    n = 0
    for m in boq_repo.markup_list(s, org, master):
        if m["scope_node_id"] is not None:
            continue
        mine = have.get(m["label"])
        values = {k: m[k] for k in _MARKUP_KEYS} | {"label": m["label"]}
        if mine is None:
            boq_repo.markup_insert(
                s, values | {"id": new_id(), "org": org, "project": target, "scope_node_id": None}
            )
        elif overwrite and mine["kind"] == m["kind"]:
            boq_repo.markup_update(s, org, mine["id"], values)
        else:
            continue
        n += 1
    return n


def _fx(uow: UnitOfWork, master: UUID, target: dict[str, Any]) -> int:
    s, org = uow.session, uow.caller.org_id
    have = {f["currency"] for f in project_repo.fx_list(s, org, target["id"])} | {target["currency"]}
    n = 0
    for f in project_repo.fx_list(s, org, master):
        if f["currency"] in have:
            continue
        project_repo.fx_insert(
            s,
            {"id": new_id(), "org": org, "p": target["id"], "currency": f["currency"], "rate": f["rate"],
             "rate_date": f["rate_date"], "source": "company template"},
        )  # fmt: skip
        n += 1
    return n


def _work(uow: UnitOfWork, job: jobs.Job) -> str | None:
    p = TemplateApply.model_validate(dict(job.payload))
    with uow.session.begin_nested():  # a failure part way leaves the project as it was
        project = _kit.open_project(uow, job.project_id)
        master = _master(uow, project["id"])
        detail: dict[str, Any] = {"markups": 0, "fx": 0, "added": [], "replaced": [], "kept": []}
        if p.resources:
            src, dst = Side(master["id"], master["currency"]), Side(project["id"], project["currency"])
            copied = copy_resources(uow, src, dst, None, How(overwrite=p.overwrite, from_master=True))
            detail |= {"added": copied.added, "replaced": copied.replaced, "kept": copied.kept}
            detail["fx"] = _fx(uow, master["id"], project)
        if p.markups:
            detail["markups"] = _markups(uow, master["id"], project["id"], p.overwrite)
        cmd = Command(
            type="library.template.apply", version=1, client_command_id=job.id, org_id=job.org_id,
            project_id=project["id"], issued_at=uow.now(), payload=dict(job.payload),
        )  # fmt: skip
        added, marks = len(detail["added"]), detail["markups"]
        summary = f"Copied the company template: {added} resources added, {marks} markups"
        _kit.record_change(uow, cmd, project["id"], Change(summary, {"op": "template", "detail": detail}))
        reprice(uow, project)
    return None


JOBS = {KIND: jobs.JobHandler("project.edit", _work)}
"""Job handlers of this module, by job kind, for the worker."""


def register(bus: CommandBus) -> None:
    """The template command."""
    bus.register("library.template.apply", 1, permission="project.edit", handler=_apply)
