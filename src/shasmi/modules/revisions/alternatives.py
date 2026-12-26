"""Alternative estimates inside one tender and the deep compare (track T1): commands, reads, export job.

An option is a whole alternative estimate frozen as its own snapshot: copied from a revision's snapshot,
or from the live BOQ when no revision is given (so the estimator prices alternative B in the BOQ and
keeps it as an option). Up to eight options per tender are open at a time (RIB Candy allows eight
alternatives in one job); discarded ones don't count. One option at a time is SELECTED as the tendered
one: selecting another puts the previous back to DRAFT.

`compare()` reads two frozen sides (each a revision or an option of the project) and explains the
change in the tender total exactly (shasmi.modules.revisions.compare). The variance report export
queues a job that builds the same compare at run time and writes it as xlsx, CSV or PDF, its totals
reconciled like every other report.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from shasmi.adapters.db import compare_repo, project_repo, revision_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules.boq.pricing import policy_of
from shasmi.modules.reports.build import reconcile
from shasmi.modules.reports.commands import job_body
from shasmi.modules.revisions.compare import (
    CAUSES,
    Compared,
    compare_buildups,
    compare_items,
    compare_resources,
)
from shasmi.modules.revisions.options import CompareExport, Option, OptionCreate, OptionPatch
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.jobs import Job, JobHandler
from shasmi.platform.uow import UnitOfWork
from shasmi.ports import protocols
from shasmi.ports.documents import Column, Report, Row

__all__ = [
    "EXPORT_KIND",
    "MAX_OPEN_OPTIONS",
    "OPTION_FIELDS",
    "compare",
    "freeze_detail",
    "option_body",
    "option_page",
    "register",
    "with_compare",
]

MAX_OPEN_OPTIONS = 8
EXPORT_KIND = "EXPORT"  # the export job kind the Job contract already names; the payload tells them apart
OPTION_FIELDS = {"net_total": "NET_COST"}
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
_MEDIA = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
    "pdf": "application/pdf",
}


def freeze_detail(uow: UnitOfWork, project: UUID, snapshot: UUID) -> None:
    """Freeze the live build-ups and project resources into a snapshot being made (detail_kept)."""
    compare_repo.detail_copy(uow.session, uow.caller.org_id, project, snapshot)


# ---- options ---------------------------------------------------------------------------------------
def option_body(uow: UnitOfWork, project: UUID, option: UUID, allowed: frozenset[str]) -> dict[str, Any]:
    """An option as the API returns it (net total only with net cost); 404 if it isn't this project's."""
    row = compare_repo.option_get(uow.session, uow.caller.org_id, project, option)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return _kit.dump(Option, row, OPTION_FIELDS, allowed)


# registry-allow-duplicate: the read side over compare_repo.option_page, with redaction
def option_page(
    uow: UnitOfWork, project: UUID, allowed: frozenset[str], *, limit: int, offset: int
) -> list[dict[str, Any]]:
    """One page of the project's options, by number."""
    rows = compare_repo.option_page(uow.session, uow.caller.org_id, project, limit=limit, offset=offset)
    return _kit.dump_rows(Option, rows, OPTION_FIELDS, allowed)


def _live_snapshot(uow: UnitOfWork, project: Mapping[str, Any], label: str) -> UUID:
    """Freeze the live BOQ as an untendered (MANUAL) snapshot with its build-ups and resources."""
    s, org, pid, snap = uow.session, uow.caller.org_id, project["id"], new_id()
    rev = revision_repo.current_rev(s, org, pid)
    compare_repo.snapshot_manual_insert(
        s,
        {"id": snap, "org": org, "project": pid, "rev": rev, "label": label,
         "net": project["net_total"], "gross": project["gross_total"], "by": uow.caller.user_id,
         "at": uow.now()},
    )  # fmt: skip
    revision_repo.snapshot_copy(s, org, pid, snap)
    revision_repo.snapshot_seal(s, org, snap)
    freeze_detail(uow, pid, snap)
    return snap


def _change(uow: UnitOfWork, project: UUID, option: UUID, d: Decision) -> dict[str, Any]:
    rev = revision_repo.current_rev(uow.session, uow.caller.org_id, project)
    return {"rev": rev, "option": option_body(uow, project, option, d.field_classes)}


def _full(uow: UnitOfWork, project: UUID) -> None:
    if compare_repo.option_counts(uow.session, uow.caller.org_id, project)[0] >= MAX_OPEN_OPTIONS:
        raise ShasmiError(
            ProblemType.CONFLICT_LOCKED,
            f"A tender has at most {MAX_OPEN_OPTIONS} open alternative estimates",
            "discard one to start another",
        )


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(OptionCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    s, org, pid = uow.session, uow.caller.org_id, project["id"]
    _full(uow, pid)
    if p.from_revision_id is not None:
        rev = revision_repo.revision_get(s, org, pid, p.from_revision_id)
        if rev is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        snap = rev["snapshot_id"]
    else:
        snap = _live_snapshot(uow, project, p.name)
    oid, no = new_id(), compare_repo.option_counts(s, org, pid)[1]
    compare_repo.option_insert(
        s,
        {"id": oid, "org": org, "project": pid, "no": no, "name": p.name,
         "note": p.note, "snapshot": snap, "by": uow.caller.user_id, "at": uow.now()},
    )  # fmt: skip
    return CommandResult(_change(uow, pid, oid, d), 201, "estimate_option", oid, {"name": p.name})


def _update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(OptionPatch, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    s, org, pid = uow.session, uow.caller.org_id, project["id"]
    oid = _kit.uuid_of(cmd, "option_id")
    row = compare_repo.option_lock(s, org, pid, oid)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(row["version"]), cmd.expected_version)
    changed = patch.model_dump(exclude_unset=True)
    for k in ("name", "status"):
        if k in changed and changed[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    current = compare_repo.option_get(s, org, pid, oid)
    assert current is not None
    new = {k: current[k] for k in ("name", "note", "status")} | changed
    if new["status"] != "DISCARDED" and current["status"] == "DISCARDED":
        _full(uow, pid)
    if new["status"] == "SELECTED":
        compare_repo.option_demote_selected(s, org, pid, oid)
    compare_repo.option_update(s, {"org": org, "id": oid} | new)
    return CommandResult(_change(uow, pid, oid, d), 200, "estimate_option", oid, {"fields": sorted(changed)})


# ---- compare ---------------------------------------------------------------------------------------
def _side(uow: UnitOfWork, project: UUID, side: UUID) -> dict[str, Any]:
    """The frozen snapshot of a revision or an option of the project (404 otherwise)."""
    s, org = uow.session, uow.caller.org_id
    rev = revision_repo.revision_get(s, org, project, side)
    snap_id = rev["snapshot_id"] if rev is not None else None
    if snap_id is None:
        opt = compare_repo.option_get(s, org, project, side)
        snap_id = opt["snapshot_id"] if opt is not None else None
    snap = compare_repo.snapshot_of(s, org, project, snap_id) if snap_id is not None else None
    if snap is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return snap


def compare(
    uow: UnitOfWork, project: Mapping[str, Any], pair: tuple[UUID, UUID], scope: str, allowed: frozenset[str]
) -> tuple[Compared, Decimal, Decimal]:
    """Compare base (path) with against: the lines of the scope, the causes, and both tender totals."""
    s, org, pid = uow.session, uow.caller.org_id, project["id"]
    base, against = (_side(uow, pid, x) for x in pair)
    policy = policy_of(project)
    totals = (Decimal(against["gross_total"]), Decimal(base["gross_total"]))
    old, new = (compare_repo.item_lines(s, org, x["id"]) for x in (against, base))
    items = compare_items(old, new, totals, policy)
    if scope != "BOQ":
        if not (base["detail_kept"] and against["detail_kept"]):
            raise ShasmiError(
                ProblemType.VALIDATION,
                "This revision was frozen before build-ups and resources were kept",
                "compare it at BOQ depth, or freeze a new revision",
            )
        net = "NET_COST" in allowed
        fetch: Callable[[Any, UUID, UUID], list[dict[str, Any]]]
        if scope == "BUILDUPS":
            fetch, cmp = compare_repo.buildup_lines, compare_buildups
        else:
            fetch, cmp = compare_repo.resource_rows, compare_resources
        lines = cmp(fetch(s, org, against["id"]), fetch(s, org, base["id"]), policy, net=net)
        items = Compared(lines, items.by_cause)
    return items, totals[1], totals[0]


# ---- variance report export ------------------------------------------------------------------------
def _export(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    body = _kit.parse(CompareExport, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    pair = (_kit.uuid_of(cmd, "revision_id"), body.against)
    compare(uow, project, pair, body.scope, d.field_classes)  # 404 / 422 now, not in the job
    payload = body.model_dump(mode="json") | {"revision_id": str(pair[0])}
    job = uow.enqueue(EXPORT_KIND, payload, project_id=project["id"])
    return CommandResult(job_body(uow, job, EXPORT_KIND), 202, "job", job, {"scope": body.scope})


def _text(v: Any) -> str | None:
    return None if v is None else format(Decimal(v), "f")


def variance_report(
    project: Mapping[str, Any], result: tuple[Compared, Decimal, Decimal], scope: str, labels: tuple[str, str]
) -> Report:
    """The compare as a printable report: the changed lines, then the causes adding up to the change."""
    cmp, base_total, against_total = result
    cols = (Column("Line", "TEXT", 3), Column("Change", "TEXT", 1), Column("What changed", "TEXT", 2),
            Column("Old qty", "QTY", 1), Column("New qty", "QTY", 1), Column("Old rate", "RATE", 1),
            Column("New rate", "RATE", 1), Column("Effect", "AMOUNT", 1))  # fmt: skip
    rows: list[Row] = [Row("HEADING", ("Changed lines",) + (None,) * 7)]
    for ln in cmp.lines:
        cells = (ln["key"], ln["change"], ", ".join(ln["fields"]), _text(ln.get("old_qty")),
                 _text(ln.get("new_qty")), _text(ln.get("old_rate")), _text(ln.get("new_rate")),
                 _text(ln.get("effect")))  # fmt: skip
        rows.append(Row("DETAIL", cells, depth=1))
    rows.append(Row("HEADING", ("Change in the tender total by cause",) + (None,) * 7))
    first = len(rows)
    for cause in CAUSES:
        rows.append(Row("ITEM", (cause.title(),) + (None,) * 6 + (_text(cmp.by_cause[cause]),), depth=1))
    change = base_total - against_total
    rows.append(Row("TOTAL", ("Change in the tender total",) + (None,) * 6 + (_text(change),),
                    sums=tuple(range(first, len(rows))), expected=_text(change), grand=True))  # fmt: skip
    notes: tuple[str, ...] = (
        f"{labels[1]} tender total {_text(against_total)}; {labels[0]} tender total {_text(base_total)}.",
    )
    if scope != "BOQ":
        notes += (
            "Line effects are the change in net cost each line carries; the causes explain the tender total.",
        )
    return Report(
        title=f"{project['code']} compare: {labels[0]} against {labels[1]}",
        subtitle=f"{project['name']} · {scope.lower()} variance report",
        columns=cols,
        rows=tuple(rows),
        amount_column=7,
        rounding_mode=str(project["rounding_mode"]),
        notes=notes,
    )


def _label(uow: UnitOfWork, project: UUID, side: UUID) -> str:
    s, org = uow.session, uow.caller.org_id
    rev = revision_repo.revision_get(s, org, project, side)
    if rev is not None:
        return str(rev["label"])
    opt = compare_repo.option_get(s, org, project, side)
    return f"Option {opt['option_no']} {opt['name']}" if opt is not None else str(side)


def _work(adapters: Any) -> Callable[[UnitOfWork, Job], str | None]:
    storage: protocols.StoragePort = adapters.storage

    def work(uow: UnitOfWork, job: Job) -> str | None:
        p = job.payload
        row = (
            project_repo.project_get(uow.session, uow.caller.org_id, job.project_id)
            if job.project_id
            else None
        )
        if row is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        allowed = uow.require("project.read", uow.project(row["id"])).field_classes
        pair = (UUID(str(p["revision_id"])), UUID(str(p["against"])))
        result = compare(uow, row, pair, str(p["scope"]), allowed)
        report = variance_report(row, result, str(p["scope"]), (_label(uow, row["id"], pair[0]),
                                                                _label(uow, row["id"], pair[1])))  # fmt: skip
        reconcile(report, policy_of(row))
        fmt = str(p["format"])
        if fmt == "pdf":
            data = adapters.render.render_pdf("NORMAL", {"report": report, "orientation": "LANDSCAPE"})
        elif fmt == "xlsx":
            data = adapters.export.write_xlsx(report)
        else:
            data = adapters.export.write_rows([c.title for c in report.columns],
                                              [[c or "" for c in r.cells] for r in report.rows])  # fmt: skip
        name = _SAFE.sub("-", f"{row['code']}-compare-{str(p['scope']).lower()}").strip("-")[:80] or "compare"
        key = f"jobs/{job.id}/{name}.{fmt}"
        storage.put(uow.caller.org_id, key, data, _MEDIA[fmt])
        return key

    return work


def with_compare(report_export: JobHandler, adapters: Any) -> JobHandler:
    """The EXPORT job handler that runs a variance report for a compare payload and a report otherwise."""
    compare_work = _work(adapters)

    def work(uow: UnitOfWork, job: Job) -> str | None:
        return (compare_work if "against" in job.payload else report_export.work)(uow, job)

    return JobHandler(report_export.permission, work)


# registry-allow-duplicate: one register() per module; the commands differ
def register(bus: CommandBus) -> None:
    """Register the option and compare export commands."""
    bus.register("estimate.option.create", 1, permission="estimate.prepare", handler=_create)
    bus.register("estimate.option.update", 1, permission="estimate.prepare", handler=_update)
    bus.register("revision.compare.export", 1, permission="project.read", handler=_export)
