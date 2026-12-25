"""The import, export and print jobs (worker side), and the file a finished job made.

`handlers(adapters)` gives the worker one JobHandler per job kind; run_due() re-checks each permission
at run time. A job's writes run in a savepoint: platform.jobs.run_claimed records a failed job in the
same transaction, so a failure part way must leave no half-imported bill behind.

Files live in storage under org/{org_id}/: imports/{id}/<sha256> (the upload), imports/{id}/parsed.json
(its rows) and jobs/{job_id}/<file name> (an export or print). The row keeps the relative key.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo, project_repo, report_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.pricing import policy_of, reprice
from shasmi.modules.order import key_after
from shasmi.modules.reports import importing
from shasmi.modules.reports.build import Selection, build_report
from shasmi.platform.audit import AuditEntry
from shasmi.platform.envelope import ActorKind, Command
from shasmi.platform.ids import new_id
from shasmi.platform.jobs import Job, JobHandler
from shasmi.platform.uow import UnitOfWork
from shasmi.ports import protocols

__all__ = ["MEDIA", "file_name_of", "handlers", "media_of"]

MEDIA = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
    "pdf": "application/pdf",
}
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def file_name_of(key: str) -> str:
    """The file name part of a job's result key."""
    return key.rsplit("/", 1)[-1]


def media_of(key: str) -> str:
    """The media type of a job's result key, by its extension."""
    return MEDIA.get(key.rsplit(".", 1)[-1], "application/octet-stream")


def _project(uow: UnitOfWork, job: Job, *, editing: bool) -> dict[str, Any]:
    if editing:
        return _kit.open_project(uow, job.project_id)
    row = project_repo.project_get(uow.session, uow.caller.org_id, job.project_id) if job.project_id else None
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return row


def _import_row(uow: UnitOfWork, job: Job) -> dict[str, Any]:
    assert job.project_id is not None
    row = report_repo.import_lock(
        uow.session, uow.caller.org_id, job.project_id, UUID(str(job.payload["import_id"]))
    )
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return row


# ---- import: parse --------------------------------------------------------------------------------
def _sheet(parser: protocols.ImportParserPort, data: bytes, name: str) -> dict[str, Any]:
    rows = list(parser.rows(data, None if name == "CSV" else name))
    header, mapping = importing.detect_header(rows)
    return {"name": name, "rows": rows, "header": header, "mapping": mapping}


def _parse(adapters: Any) -> Callable[[UnitOfWork, Job], str | None]:
    storage: protocols.StoragePort = adapters.storage
    parser: protocols.ImportParserPort = adapters.import_parser

    def work(uow: UnitOfWork, job: Job) -> str | None:
        _project(uow, job, editing=False)
        imp = _import_row(uow, job)
        org, now = uow.caller.org_id, uow.now()
        data = storage.get(org, imp["source_key"])
        try:
            sheets = [_sheet(parser, data, name) for name in parser.sheets(data)]
        except Exception as exc:  # a malformed file is the user's to fix, never a retry
            why = (
                exc.detail or exc.title
                if isinstance(exc, ShasmiError)
                else "the file is damaged or not a bill"
            )
            issue = {"sheet": "", "row": 0, "column": None, "message": f"The file can't be read: {why}"}
            v = {"status": "FAILED", "sheets": [], "mapping": [], "issues": [issue]}
            report_repo.import_set_parsed(uow.session, org, imp["id"], v, now)
            raise ShasmiError(ProblemType.VALIDATION, "The file can't be read") from None
        issues, listed, mapping = [], [], None
        for s in sheets:
            if s["header"] is None:
                msg = f"No header row found in the first {importing.HEADER_SCAN} rows"
                issues.append({"sheet": s["name"], "row": 0, "column": None, "message": msg})
                listed.append({"name": s["name"], "rows": len(s["rows"]), "columns": []})
                continue
            cols = importing.header_columns(s["rows"][s["header"]])
            data_rows = sum(1 for r in s["rows"][s["header"] + 1 :] if any(c.strip() for c in r))
            listed.append({"name": s["name"], "rows": data_rows, "columns": cols})
            mapping = mapping or s["mapping"]
        key = f"imports/{imp['id']}/parsed.json"
        parsed = {s["name"]: {"header": s["header"], "rows": s["rows"]} for s in sheets}
        storage.put(org, key, json.dumps(parsed).encode(), "application/json")
        v = {
            "status": "READY",
            "parsed_key": key,
            "sheets": listed,
            "mapping": mapping or [],
            "issues": issues,
        }
        report_repo.import_set_parsed(uow.session, org, imp["id"], v, now)
        return None

    return work


# ---- import: apply --------------------------------------------------------------------------------
def _header_row(rows: list[list[str]], detected: int | None, asked: int, columns: set[str]) -> int:
    """The 0-based header row: the one asked for when it holds every mapped column, else (when the
    default 1 was left) the detected one, else 422."""
    for i in (asked - 1, detected if asked == 1 else None):
        if i is not None and i < len(rows) and columns <= set(importing.header_columns(rows[i])):
            return i
    raise ShasmiError(ProblemType.VALIDATION, "The mapped columns are not in the header row")


def _target_bill(
    uow: UnitOfWork, project: Mapping[str, Any], job: Job, imp: Mapping[str, Any]
) -> tuple[Any, str]:
    org = uow.caller.org_id
    into = job.payload.get("into_bill_id")
    if into:
        bill = boq_repo.node_lock(uow.session, org, project["id"], UUID(str(into)))
        if bill is None or bill["node_type"] != "BILL":
            raise ShasmiError(ProblemType.VALIDATION, "The bill to import into is gone")
        return bill["id"], bill["path"]
    bid = new_id()
    roots = boq_repo.sibling_keys(uow.session, org, project["id"], None)
    last = str(roots[-1]["sort_key"]) if roots else None
    desc = f"{job.payload['sheet']} ({imp['file_name']})"[:4000]
    boq_repo.node_insert(
        uow.session,
        {"id": bid, "org": org, "project": project["id"], "parent": None, "path": bid.hex,
         "sort_key": key_after([str(r["sort_key"]) for r in roots], last), "node_type": "BILL",
         "ref_code": None, "description": desc, "unit": None, "qty": None},
    )  # fmt: skip
    return bid, bid.hex


def _plug(rate: Any) -> dict[str, Any]:
    return {"pricing_mode": "PLUG", "plug_rate": rate, "plug_category": "S", "lump_sum": None,
            "rate_override": None, "rate_override_basis": None, "sum_kind": None, "sum_amount": None,
            "addition_pct": 0, "ra_divisor": 1}  # fmt: skip


def _insert_plan(
    uow: UnitOfWork, project: Mapping[str, Any], bill: tuple[Any, str], planned: list[importing.Planned]
) -> list[Any]:
    org, s = uow.caller.org_id, uow.session
    stack: list[tuple[Any, str]] = [bill]  # (id, path) of the open heading at each depth
    last: dict[Any, str | None] = {}
    made: list[Any] = []
    for p in planned:
        depth = min(p.depth, len(stack))
        parent, path = stack[depth - 1]
        if parent not in last:
            kids = boq_repo.sibling_keys(s, org, project["id"], parent)
            last[parent] = str(kids[-1]["sort_key"]) if kids else None
        key = key_after([], last[parent])
        last[parent] = key
        nid, item = new_id(), p.node_type == "ITEM"
        boq_repo.node_insert(
            s,
            {"id": nid, "org": org, "project": project["id"], "parent": parent, "path": f"{path}.{nid.hex}",
             "sort_key": key, "node_type": p.node_type, "ref_code": p.ref_code, "description": p.description,
             "unit": p.unit if item else None, "qty": p.qty if item else None},
        )  # fmt: skip
        if p.node_type == "ITEM" and p.rate is not None:
            boq_repo.node_set_pricing(s, org, nid, _plug(p.rate))
        if p.node_type in {"LEVEL", "SUBLEVEL"}:
            del stack[depth:]
            stack.append((nid, f"{path}.{nid.hex}"))
        made.append(nid)
    return made


def _apply(adapters: Any) -> Callable[[UnitOfWork, Job], str | None]:
    storage: protocols.StoragePort = adapters.storage

    def work(uow: UnitOfWork, job: Job) -> str | None:
        project = _project(uow, job, editing=True)
        imp = _import_row(uow, job)
        if imp["status"] != "READY":
            raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This import was already applied")
        mapping = [dict(m) for m in job.payload["mapping"]]
        for field in ("QTY", "RATE"):
            if any(m["field"] == field for m in mapping):
                uow.require(
                    {"QTY": "boq.qty.edit", "RATE": "boq.rate.edit"}[field], uow.project(project["id"])
                )
        parsed = json.loads(storage.get(uow.caller.org_id, imp["parsed_key"]))
        sheet = parsed.get(job.payload["sheet"])
        if sheet is None:
            raise ShasmiError(ProblemType.VALIDATION, "No such sheet in this file")
        columns = {m["column"] for m in mapping if m["field"] != "IGNORE"}
        header = _header_row(sheet["rows"], sheet["header"], int(job.payload.get("header_row", 1)), columns)
        planned, issues = importing.plan(
            job.payload["sheet"], sheet["rows"], header, mapping, policy_of(project)
        )
        with uow.session.begin_nested():
            bill = _target_bill(uow, project, job, imp)
            made = _insert_plan(uow, project, bill, planned)
            cmd = Command.model_validate(job.payload["command"])
            summary = f"Imported {sum(p.node_type == 'ITEM' for p in planned)} items from {imp['file_name']}"
            _kit.record_change(uow, cmd, project["id"], Change(summary, {"op": "import"}, (bill[0], *made)))
            reprice(uow, project)
            report_repo.import_set_applied(
                uow.session,
                uow.caller.org_id,
                imp["id"],
                {"bill": bill[0], "issues": issues, "at": uow.now()},
            )
            uow.audit(
                AuditEntry(
                    "boq.import.apply",
                    ActorKind.WORKER,
                    uow.caller.user_id,
                    "boq_import",
                    imp["id"],
                    {"job": str(job.id), "nodes": len(made), "bill": str(bill[0])},
                )
            )
        return None

    return work


# ---- exports and prints ---------------------------------------------------------------------------
def _selection(job: Job) -> Selection:
    p = job.payload
    return Selection(
        str(p["report"]), str(p.get("layout", "NORMAL")), tuple(UUID(b) for b in p.get("bill_ids", []))
    )


def _file(project: Mapping[str, Any], job: Job, ext: str) -> str:
    name = _SAFE.sub("-", f"{project['code']}-{str(job.payload['report']).lower().replace('_', '-')}")
    return f"jobs/{job.id}/{name.strip('-')[:80] or 'report'}.{ext}"


def _export(adapters: Any, kind: str) -> Callable[[UnitOfWork, Job], str | None]:
    storage: protocols.StoragePort = adapters.storage

    def work(uow: UnitOfWork, job: Job) -> str | None:
        project = _project(uow, job, editing=False)
        allowed = uow.require("project.read", uow.project(project["id"])).field_classes
        report = build_report(uow, project, _selection(job), allowed)
        if kind == "PRINT":
            ctx = {"report": report, "paper": job.payload.get("paper", "A4"),
                   "orientation": job.payload.get("orientation", "PORTRAIT")}  # fmt: skip
            data, ext = adapters.render.render_pdf(str(job.payload.get("layout", "NORMAL")), ctx), "pdf"
        elif job.payload["format"] == "XLSX":
            data, ext = adapters.export.write_xlsx(report), "xlsx"
        else:
            header = [c.title for c in report.columns]
            data, ext = (
                adapters.export.write_rows(header, [[c or "" for c in r.cells] for r in report.rows]),
                "csv",
            )
        key = _file(project, job, ext)
        storage.put(uow.caller.org_id, key, data, MEDIA[ext])
        return key

    return work


def handlers(adapters: Any) -> dict[str, JobHandler]:
    """The job kinds this module runs, wired to the profile's adapters (storage, parser, render, export)."""
    return {
        "IMPORT_PARSE": JobHandler("boq.structure.edit", _parse(adapters)),
        "IMPORT_APPLY": JobHandler("boq.structure.edit", _apply(adapters)),
        "EXPORT": JobHandler("project.read", _export(adapters, "EXPORT")),
        "PRINT": JobHandler("project.read", _export(adapters, "PRINT")),
    }
