"""Takeoff jobs (worker side): split a drawing set into sheets, overlay a sheet revision, apply quantities
to the BOQ and export measurements.

Files live in storage under org/{org_id}/: drawings/{file_id}/<sha256> (the uploaded PDF),
sheets/{sheet_id}/compare/{against}.json (a revision overlay) and jobs/{job_id}/<name> (an export).

A revision copies the old sheet's viewports and measurements onto the new sheet. A copied measurement
that touches a changed region is UNREVIEWED until someone checks or redraws it; the rest are REMATCHED.
Only measurements on current sheets count, and an item with an unreviewed measurement, an uncalibrated
one, or one in another unit than the item keeps its quantity until that is sorted out.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo, project_repo, takeoff_repo
from shasmi.adapters.files.drawings import Box, PdfDrawings
from shasmi.core.money import D
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.pricing import reprice
from shasmi.modules.reports.jobs import MEDIA
from shasmi.modules.takeoff.commands import aspect_of, remeasure
from shasmi.platform.audit import AuditEntry
from shasmi.platform.envelope import ActorKind, Command
from shasmi.platform.ids import new_id
from shasmi.platform.jobs import Job, JobHandler
from shasmi.platform.uow import UnitOfWork
from shasmi.ports import protocols
from shasmi.ports.documents import Column, Report, Row

__all__ = ["compare_key", "counted_totals", "handlers", "regions_wire", "touches"]

EXPORT_COLUMNS = (
    "Sheet",
    "Revision",
    "Page",
    "Label",
    "BOQ ref",
    "BOQ item",
    "Measure",
    "Review",
    "Qty",
    "Unit",
)
_PAD = D("0.005")  # a measurement this close to a changed region counts as touching it


def compare_key(sheet: UUID, against: UUID) -> str:
    """Where a sheet's overlay against another revision is stored."""
    return f"sheets/{sheet}/compare/{against}.json"


def regions_wire(boxes: Sequence[Box]) -> list[list[dict[str, str]]]:
    """Rectangles as closed four-point regions in normalised decimal strings."""

    def s(v: float) -> str:
        return format(D(f"{min(max(v, 0.0), 1.0):.6f}"), "f")

    return [
        [{"x": s(a), "y": s(b)}, {"x": s(c), "y": s(b)}, {"x": s(c), "y": s(d)}, {"x": s(a), "y": s(d)}]
        for a, b, c, d in boxes
    ]


def touches(coords: Mapping[str, Any], regions: Sequence[Sequence[Mapping[str, str]]]) -> bool:
    """Whether a measurement's bounding box (padded) meets any changed region."""
    pts = [*coords.get("points", []), *(p for h in coords.get("cutouts", []) for p in h)]
    xs, ys = [D(str(p["x"])) for p in pts], [D(str(p["y"])) for p in pts]
    if not xs:
        return False
    x0, x1, y0, y1 = min(xs) - _PAD, max(xs) + _PAD, min(ys) - _PAD, max(ys) + _PAD
    for r in regions:
        rx, ry = [D(p["x"]) for p in r], [D(p["y"]) for p in r]
        if min(rx) <= x1 and x0 <= max(rx) and min(ry) <= y1 and y0 <= max(ry):
            return True
    return False


def signed(m: Mapping[str, Any]) -> Decimal | None:
    """A measurement's quantity with deductions negative (None when uncalibrated)."""
    q = m["qty"]
    return None if q is None else (-q if m["deduct"] else q)


def counted_totals(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Legend rows: per BOQ item (or label when unlinked), geometry and unit, the signed total and count."""
    out: dict[tuple[Any, ...], dict[str, Any]] = {}
    for m in rows:
        key = (m["boq_item_id"], None if m["boq_item_id"] else m["label"], m["geometry"], m["unit"])
        row = out.setdefault(
            key,
            {
                "boq_item_id": key[0],
                "label": key[1],
                "geometry": m["geometry"],
                "unit": m["unit"],
                "qty": D(0),
                "count": 0,
            },
        )
        q = signed(m)
        row["qty"] += q if q is not None else D(0)
        row["count"] += 1
    return list(out.values())


def _project(uow: UnitOfWork, job: Job) -> dict[str, Any]:
    row = project_repo.project_get(uow.session, uow.caller.org_id, job.project_id) if job.project_id else None
    if row is None or row["archived_at"] is not None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return row


def _file(uow: UnitOfWork, project: UUID, file_id: UUID) -> tuple[str, str]:
    """(storage key, file name) of an uploaded drawing."""
    row = takeoff_repo.attachment_get(uow.session, uow.caller.org_id, project, file_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return str(row["storage_key"]), str(row["file_name"])


def _pt(v: float) -> Decimal:
    return D(f"{v:.3f}")


# ---- split ----------------------------------------------------------------------------------------
def _split(adapters: Any) -> Callable[[UnitOfWork, Job], str | None]:
    storage: protocols.StoragePort = adapters.storage
    pdf = PdfDrawings()

    def work(uow: UnitOfWork, job: Job) -> str | None:
        project = _project(uow, job)
        file_id = UUID(str(job.payload["file_id"]))
        key, name = _file(uow, project["id"], file_id)
        info = pdf.info(storage.get(uow.caller.org_id, key))
        stem = PurePosixPath(name).stem[:30] or "Sheet"
        for i, (w, h) in enumerate(info.pages, start=1):
            takeoff_repo.sheet_insert(
                uow.session,
                {
                    "id": new_id(),
                    "org": uow.caller.org_id,
                    "project": project["id"],
                    "sheet_no": stem if len(info.pages) == 1 else f"{stem}-{i}",
                    "rev_no": None,
                    "file": file_id,
                    "page": i,
                    "supersedes": None,
                    "w": _pt(w),
                    "h": _pt(h),
                    "at": uow.now(),
                },
            )
        return None

    return work


# ---- revise ---------------------------------------------------------------------------------------
def _revise(adapters: Any) -> Callable[[UnitOfWork, Job], str | None]:
    storage: protocols.StoragePort = adapters.storage
    pdf = PdfDrawings()

    def work(uow: UnitOfWork, job: Job) -> str | None:
        project = _project(uow, job)
        org, s = uow.caller.org_id, uow.session
        old = takeoff_repo.sheet_get(s, org, project["id"], UUID(str(job.payload["sheet_id"])))
        if old is None or takeoff_repo.sheet_lock(s, org, project["id"], old["id"]) is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        if old["superseded_by_id"] is not None:
            raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This sheet already has a newer revision")
        file_id = UUID(str(job.payload["file_id"]))
        new_key, _ = _file(uow, project["id"], file_id)
        new_data, old_data = storage.get(org, new_key), storage.get(org, str(old["storage_key"]))
        info = pdf.info(new_data)
        page = int(old["page_no"]) if len(info.pages) >= int(old["page_no"]) > 1 else 1
        removed, added = pdf.diff(old_data, int(old["page_no"]), new_data, page)
        w, h = info.pages[page - 1]
        sid = new_id()
        takeoff_repo.sheet_insert(
            s,
            {
                "id": sid,
                "org": org,
                "project": project["id"],
                "sheet_no": old["sheet_no"],
                "rev_no": None,
                "file": file_id,
                "page": page,
                "supersedes": old["id"],
                "w": _pt(w),
                "h": _pt(h),
                "at": uow.now(),
            },
        )
        vmap: dict[UUID, UUID] = {}
        rows = []
        for v in takeoff_repo.viewports_of(s, org, old["id"]):
            vmap[v["id"]] = new_id()
            rows.append(
                {
                    "id": vmap[v["id"]],
                    "name": v["name"],
                    "bbox": v["bbox"],
                    "scale": v["scale"],
                    "unit": v["unit"],
                }
            )
        takeoff_repo.viewports_replace(
            s, {"org": org, "project": project["id"], "sheet": sid, "now": uow.now()}, rows, set()
        )
        regions = regions_wire(removed) + regions_wire(added)
        unreviewed: list[str] = []
        rematched: list[str] = []
        for m in takeoff_repo.markups_of_sheet(s, org, old["id"]):
            mid, state = new_id(), "UNREVIEWED" if touches(m["coords"], regions) else "REMATCHED"
            (unreviewed if state == "UNREVIEWED" else rematched).append(str(mid))
            takeoff_repo.markup_insert(
                s,
                {
                    "id": mid,
                    "org": org,
                    "project": project["id"],
                    "sheet": sid,
                    "item": m["boq_item_id"],
                    "geometry": m["geometry"],
                    "coords": m["coords"],
                    "deduct": m["deduct"],
                    "qty": m["qty"],
                    "unit": m["unit"],
                    "viewport": vmap.get(m["viewport_id"]) if m["viewport_id"] else None,
                    "label": m["label"],
                    "depth": m["depth"],
                    "height": m["height"],
                    "review_state": state,
                },
            )
        new = takeoff_repo.sheet_get(s, org, project["id"], sid)
        assert new is not None
        if aspect_of(new) != aspect_of(old):
            remeasure(uow, new)
        compare = {
            "sheet_id": str(sid),
            "against": str(old["id"]),
            "removed_regions": regions_wire(removed),
            "added_regions": regions_wire(added),
            "unreviewed": unreviewed,
            "rematched": rematched,
        }
        storage.put(org, compare_key(sid, old["id"]), json.dumps(compare).encode(), "application/json")
        return None

    return work


# ---- apply ----------------------------------------------------------------------------------------
def _apply(adapters: Any) -> Callable[[UnitOfWork, Job], str | None]:
    def work(uow: UnitOfWork, job: Job) -> str | None:
        project = _kit.open_project(uow, job.project_id)
        org, s = uow.caller.org_id, uow.session
        asked = {UUID(str(i)) for i in job.payload.get("item_ids", [])}
        by_item: dict[UUID, list[dict[str, Any]]] = {}
        for m in takeoff_repo.markups_counted(s, org, project["id"]):
            if m["boq_item_id"] is not None and (not asked or m["boq_item_id"] in asked):
                by_item.setdefault(m["boq_item_id"], []).append(m)
        applied, held = [], []
        with s.begin_nested():
            before: dict[str, Any] = {}
            for item in sorted(asked | by_item.keys(), key=str):
                uow.require("boq.qty.edit", uow.bill(item))
                node = boq_repo.node_lock(s, org, project["id"], item)
                ms = by_item.get(item, [])
                qs = [signed(m) for m in ms]
                units = {m["unit"] for m in ms}
                if (
                    node is None
                    or node["node_type"] != "ITEM"
                    or not ms
                    or any(m["review_state"] == "UNREVIEWED" for m in ms)
                    or any(q is None for q in qs)
                    or len(units) != 1
                    or (node["unit"] and node["unit"].strip().lower() != str(next(iter(units))).lower())
                ):
                    held.append(str(item))
                    continue
                total = sum((q for q in qs if q is not None), D(0))
                before[str(item)] = {
                    "qty": None if node["qty"] is None else format(node["qty"], "f"),
                    "qty_source": node["qty_source"],
                }
                boq_repo.node_set_qty(s, org, item, node | {"qty": total, "qty_source": "TAKEOFF"})
                applied.append(item)
            if applied:
                cmd = Command.model_validate(job.payload["command"])
                summary = f"Set {len(applied)} quantities from takeoff"
                _kit.record_change(
                    uow,
                    cmd,
                    project["id"],
                    Change(summary, {"op": "takeoff", "items": before}, tuple(applied)),
                )
                reprice(uow, project)
            uow.audit(
                AuditEntry(
                    "takeoff.quantities.apply",
                    ActorKind.WORKER,
                    uow.caller.user_id,
                    "project",
                    project["id"],
                    {"job": str(job.id), "applied": len(applied), "held": held[:50]},
                )
            )
        return None

    return work


# ---- export ---------------------------------------------------------------------------------------
def export_rows(uow: UnitOfWork, project: UUID) -> list[list[str]]:
    """Every counted measurement as text cells, in EXPORT_COLUMNS order."""
    org, s = uow.caller.org_id, uow.session
    rows = takeoff_repo.markups_counted(s, org, project)
    sheets: dict[UUID, dict[str, Any] | None] = {}
    items = takeoff_repo.item_units(s, org, project, [m["boq_item_id"] for m in rows if m["boq_item_id"]])
    out = []
    for m in rows:
        sh = sheets.setdefault(m["sheet_id"], takeoff_repo.sheet_get(s, org, project, m["sheet_id"]))
        it = items.get(m["boq_item_id"]) or {}
        q = signed(m)
        out.append(
            [
                "" if sh is None else str(sh["sheet_no"]),
                "" if sh is None else str(sh["rev_no"] or ""),
                "" if sh is None else str(sh["page_no"]),
                m["label"] or "",
                str(it.get("ref_code") or ""),
                str(it.get("description") or ""),
                m["geometry"],
                m["review_state"],
                "" if q is None else format(q, "f"),
                m["unit"] or "",
            ]
        )
    return out


def _export(adapters: Any) -> Callable[[UnitOfWork, Job], str | None]:
    storage: protocols.StoragePort = adapters.storage

    def work(uow: UnitOfWork, job: Job) -> str | None:
        project = _project(uow, job)
        rows = export_rows(uow, project["id"])
        fmt = str(job.payload.get("format", "xlsx"))
        if fmt == "csv":
            data = adapters.export.write_rows(list(EXPORT_COLUMNS), rows)
        else:
            cols = tuple(
                Column(c, "QTY" if c == "Qty" else "TEXT", places=6 if c == "Qty" else 0)
                for c in EXPORT_COLUMNS
            )
            report = Report(
                f"{project['code']} takeoff",
                str(project["name"]),
                cols,
                tuple(Row("DETAIL", tuple(r)) for r in rows),
                qty_column=8,
            )
            data = adapters.export.write_xlsx(report)
        key = f"jobs/{job.id}/{project['code']}-takeoff.{fmt}".replace(" ", "-")
        storage.put(uow.caller.org_id, key, data, MEDIA[fmt])
        return key

    return work


# registry-allow-duplicate: every module's handlers() has this shape; the job kinds differ
def handlers(adapters: Any) -> dict[str, JobHandler]:
    """The takeoff job kinds, wired to the profile's adapters (storage, export)."""
    return {
        "TAKEOFF_SPLIT": JobHandler("takeoff.edit", _split(adapters)),
        "TAKEOFF_REVISE": JobHandler("takeoff.edit", _revise(adapters)),
        "TAKEOFF_APPLY": JobHandler("boq.qty.edit", _apply(adapters)),
        "TAKEOFF_EXPORT": JobHandler("project.read", _export(adapters)),
    }
