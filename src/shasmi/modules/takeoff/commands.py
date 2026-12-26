"""Takeoff commands: drawings and sheets, viewports and scales, measurements, tool sets, models.

Measuring changes no estimate figure, so it works on a locked estimate (the project must not be
archived); only `takeoff.quantities.apply` writes BOQ quantities, as a job that checks boq.qty.edit on
each item. After a measurement changes, an item whose quantity already comes from takeoff is applied
again in the same transaction's job when the caller may edit its quantity, so the BOQ follows the drawing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field

from shasmi.adapters.db import boq_repo, takeoff_repo
from shasmi.api.types import StrictModel
from shasmi.core.money import D
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules.reports.commands import job_body
from shasmi.modules.takeoff import geometry
from shasmi.modules.takeoff.schemas import (
    ApplyQuantities,
    MeasurementCreate,
    MeasurementPatch,
    SheetPatch,
    ToolSets,
    Viewport,
)
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = [
    "COMMANDS",
    "ExportAsk",
    "FileUpload",
    "aspect_of",
    "measurement_body",
    "register",
    "remeasure",
    "sheet_body",
    "sheet_list_body",
    "toolsets_body",
]

COMMANDS = (
    "takeoff.drawing.upload",
    "takeoff.sheet.update",
    "takeoff.sheet.revise",
    "takeoff.measurement.create",
    "takeoff.measurement.update",
    "takeoff.measurement.delete",
    "takeoff.quantities.apply",
    "takeoff.export",
    "takeoff.toolsets.set",
    "takeoff.model.upload",
)
Pt = tuple[Decimal, Decimal]


class FileUpload(StrictModel):
    """An upload's stored bytes (the bytes are in storage, never in the command)."""

    file_name: Annotated[str, Field(min_length=1, max_length=200)]
    size_bytes: Annotated[int, Field(ge=1, le=100 * 1024 * 1024)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    source_key: Annotated[str, Field(max_length=300)]


class ExportAsk(StrictModel):
    """takeoff.export payload."""

    format: Literal["xlsx", "csv"] = "xlsx"


# ---- bodies ---------------------------------------------------------------------------------------
def _pts(raw: Iterable[Mapping[str, Any]]) -> list[Pt]:
    return [(D(str(p["x"])), D(str(p["y"]))) for p in raw]


def _wire(points: Sequence[Pt]) -> list[dict[str, str]]:
    return [{"x": format(x, "f"), "y": format(y, "f")} for x, y in points]


def _viewport_wire(v: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(v["id"]),
        "name": v["name"],
        "corners": v["bbox"],
        "scale": None if v["scale"] is None else format(v["scale"], "f"),
        "unit": v["unit"],
        "calibration": None,
        "ratio": None,
    }


def aspect_of(sheet: Mapping[str, Any]) -> Decimal:
    """Page height / width (1 when the page size isn't known)."""
    w, h = sheet.get("page_width"), sheet.get("page_height")
    return D(1) if not w or not h else D(h) / D(w)


def sheet_body(uow: UnitOfWork, project: UUID, sheet_id: UUID) -> dict[str, Any]:
    """A live sheet as the API returns it, or 404."""
    s = takeoff_repo.sheet_get(uow.session, uow.caller.org_id, project, sheet_id)
    if s is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    vps = takeoff_repo.viewports_of(uow.session, uow.caller.org_id, sheet_id)
    return _sheet_wire(s, vps)


def _sheet_wire(s: Mapping[str, Any], vps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    dec = {k: None if s[k] is None else format(s[k], "f") for k in ("page_width", "page_height")}
    return {
        "id": str(s["id"]),
        "sheet_no": s["sheet_no"],
        "rev_no": s["rev_no"],
        "page_no": s["page_no"],
        "supersedes_id": None if s["supersedes_id"] is None else str(s["supersedes_id"]),
        "viewports": [_viewport_wire(v) for v in vps],
        "measurement_count": s["measurement_count"],
        "unreviewed_count": s["unreviewed_count"],
        "version": int(s["version"]),
        "file_name": s["file_name"],
        "superseded_by_id": None if s["superseded_by_id"] is None else str(s["superseded_by_id"]),
    } | dec


def sheet_list_body(uow: UnitOfWork, project: UUID, offset: int, limit: int) -> list[dict[str, Any]]:
    """A page of sheets as the API returns them."""
    org = uow.caller.org_id
    rows = takeoff_repo.sheet_list(uow.session, org, project, offset, limit)
    return [_sheet_wire(r, takeoff_repo.viewports_of(uow.session, org, r["id"])) for r in rows]


def measurement_body(m: Mapping[str, Any]) -> dict[str, Any]:
    """A measurement row as the API returns it."""
    c = m["coords"]

    def dec(v: Any) -> str | None:
        return None if v is None else format(v, "f")

    return {
        "id": str(m["id"]),
        "sheet_id": str(m["sheet_id"]),
        "geometry": m["geometry"],
        "points": c.get("points", []),
        "cutouts": c.get("cutouts", []),
        "viewport_id": None if m["viewport_id"] is None else str(m["viewport_id"]),
        "boq_item_id": None if m["boq_item_id"] is None else str(m["boq_item_id"]),
        "label": m["label"],
        "depth": dec(m["depth"]),
        "height": dec(m["height"]),
        "deduct": bool(m["deduct"]),
        "qty": dec(m["qty"]),
        "unit": m["unit"],
        "review_state": m["review_state"],
        "version": int(m["version"]),
    }


def toolsets_body(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The tool sets wire body."""
    return {"sets": {r["name"]: r["tools"] for r in rows}}


def _at(uow: UnitOfWork, project: Mapping[str, Any], sheet: Mapping[str, Any]) -> dict[str, Any]:
    return {"org": uow.caller.org_id, "project": project["id"], "sheet": sheet["id"], "now": uow.now()}


# ---- shared checks --------------------------------------------------------------------------------
def _sheet(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    sid = _kit.uuid_of(cmd, "sheet_id")
    locked = takeoff_repo.sheet_lock(uow.session, uow.caller.org_id, project["id"], sid)
    sheet = takeoff_repo.sheet_get(uow.session, uow.caller.org_id, project["id"], sid) if locked else None
    if sheet is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return project, sheet


def _check_item(uow: UnitOfWork, project: UUID, item: UUID | None) -> None:
    if item is None:
        return
    node = boq_repo.node_get(uow.session, uow.caller.org_id, project, item)
    if node is None or node["node_type"] != "ITEM":
        raise ShasmiError(ProblemType.VALIDATION, "Link a measurement to a live BOQ item of this project")


def _inside(p: Pt, bbox: Sequence[Mapping[str, Any]]) -> bool:
    (ax, ay), (bx, by) = _pts(bbox)
    return min(ax, bx) <= p[0] <= max(ax, bx) and min(ay, by) <= p[1] <= max(ay, by)


def _viewport(
    vps: Sequence[Mapping[str, Any]], asked: UUID | None, points: Sequence[Pt]
) -> Mapping[str, Any] | None:
    """The viewport asked for (must be the sheet's), else the first one holding every point."""
    if asked is not None:
        for v in vps:
            if v["id"] == asked:
                return v
        raise ShasmiError(ProblemType.VALIDATION, "That viewport isn't on this sheet")
    for v in vps:
        if all(_inside(p, v["bbox"]) for p in points):
            return v
    return None


def _quantity(row: Mapping[str, Any], vp: Mapping[str, Any] | None, aspect: Decimal) -> geometry.Measured:
    c = row["coords"]
    shape = geometry.Shape(
        row["geometry"],
        _pts(c["points"]),
        [_pts(h) for h in c.get("cutouts", [])],
        row.get("depth"),
        row.get("height"),
    )
    if vp is None:
        return geometry.measure(shape, geometry.Scale(None, None, aspect))
    return geometry.measure(shape, geometry.Scale(vp["scale"], vp["unit"], aspect))


def _reapply(uow: UnitOfWork, cmd: Command, project: UUID, items: Iterable[UUID | None]) -> None:
    """Queue an apply for items already measured from takeoff, where the caller may set their quantity."""
    ids = sorted({i for i in items if i is not None}, key=str)
    if not ids:
        return
    nodes = takeoff_repo.item_units(uow.session, uow.caller.org_id, project, ids)
    due = [
        str(i)
        for i in ids
        if (n := nodes.get(i))
        and n["qty_source"] == "TAKEOFF"
        and uow.decide("boq.qty.edit", uow.bill(i)).allowed
    ]
    if due:
        uow.enqueue(
            "TAKEOFF_APPLY", {"item_ids": due, "command": cmd.model_dump(mode="json")}, project_id=project
        )


# ---- drawings and sheets --------------------------------------------------------------------------
def _upload(uow: UnitOfWork, cmd: Command, d: Decision, kind: str) -> CommandResult:
    p = _kit.parse(FileUpload, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    att = _kit.uuid_of(cmd, "file_id")
    extra: dict[str, Any] = {}
    if kind == "TAKEOFF_REVISE":
        _, old = _sheet(uow, cmd)
        if old["superseded_by_id"] is not None:
            raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This sheet already has a newer revision")
        extra = {"sheet_id": str(old["id"])}
    takeoff_repo.attachment_insert(
        uow.session,
        {
            "id": att,
            "org": uow.caller.org_id,
            "project": project["id"],
            "file_name": p.file_name,
            "mime": "application/pdf",
            "sha": p.sha256,
            "key": p.source_key,
            "by": uow.caller.user_id,
            "at": uow.now(),
        },
    )
    job = uow.enqueue(kind, {"file_id": str(att)} | extra, project_id=project["id"])
    return CommandResult(job_body(uow, job, kind), 202, "attachment", att, {"bytes": p.size_bytes})


def _upload_drawing(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _upload(uow, cmd, d, "TAKEOFF_SPLIT")


def _revise(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _upload(uow, cmd, d, "TAKEOFF_REVISE")


def _resolve_viewport(v: Viewport, sheet: Mapping[str, Any]) -> tuple[Decimal | None, str | None]:
    if v.calibration is not None:
        c = v.calibration
        cal = geometry.Calibration((c.a.x, c.a.y), (c.b.x, c.b.y), c.length)
        return geometry.scale_from_calibration(cal, aspect_of(sheet)), v.unit
    if v.ratio is not None:
        if not sheet.get("page_width"):
            raise ShasmiError(ProblemType.VALIDATION, "This sheet's page size isn't known; calibrate instead")
        return geometry.scale_from_ratio(v.ratio, v.unit or "", D(sheet["page_width"])), v.unit
    return v.scale, v.unit


def remeasure(uow: UnitOfWork, sheet: Mapping[str, Any]) -> set[UUID]:
    """Recompute every measurement on a sheet from its viewports; returns the items whose totals moved."""
    org = uow.caller.org_id
    vps = takeoff_repo.viewports_of(uow.session, org, sheet["id"])
    moved: set[UUID] = set()
    for m in takeoff_repo.markups_of_sheet(uow.session, org, sheet["id"]):
        keep = m["viewport_id"] if any(v["id"] == m["viewport_id"] for v in vps) else None
        vp = _viewport(vps, keep, _pts(m["coords"]["points"]))
        got = _quantity(m, vp, aspect_of(sheet))
        if (got.qty, got.unit, None if vp is None else vp["id"]) != (m["qty"], m["unit"], m["viewport_id"]):
            vid = None if vp is None else vp["id"]
            takeoff_repo.markup_set(
                uow.session,
                org,
                m | {"item": m["boq_item_id"], "qty": got.qty, "unit": got.unit, "viewport": vid},
            )
            if m["boq_item_id"] is not None:
                moved.add(m["boq_item_id"])
    return moved


def _update_sheet(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(SheetPatch, cmd)
    project, sheet = _sheet(uow, cmd)
    expect_version(int(sheet["version"]), cmd.expected_version)
    changed = patch.model_dump(exclude_unset=True)
    org = uow.caller.org_id
    sheet_no = changed.get("sheet_no") or sheet["sheet_no"]
    rev_no = changed["rev_no"] if "rev_no" in changed else sheet["rev_no"]
    takeoff_repo.sheet_set(uow.session, org, sheet["id"], (sheet_no, rev_no))
    moved: set[UUID] = set()
    if "viewports" in changed:
        existing = {v["id"] for v in takeoff_repo.viewports_of(uow.session, org, sheet["id"])}
        rows = []
        for v in patch.viewports:
            if v.id is not None and v.id not in existing:
                raise ShasmiError(ProblemType.VALIDATION, "A viewport id isn't on this sheet")
            scale, unit = _resolve_viewport(v, sheet)
            rows.append(
                {
                    "id": v.id or new_id(),
                    "name": v.name,
                    "scale": scale,
                    "unit": unit,
                    "bbox": [p.model_dump(mode="json") for p in v.corners],
                }
            )
        takeoff_repo.viewports_replace(uow.session, _at(uow, project, sheet), rows, existing)
        moved = remeasure(uow, sheet)
    _reapply(uow, cmd, project["id"], moved)
    body = sheet_body(uow, project["id"], sheet["id"])
    return CommandResult(body, 200, "drawing_sheet", sheet["id"], {"viewports": len(body["viewports"])})


# ---- measurements ---------------------------------------------------------------------------------
def _coords(points: Sequence[Any], cutouts: Sequence[Sequence[Any]]) -> dict[str, Any]:
    return {
        "points": [p.model_dump(mode="json") for p in points],
        "cutouts": [[p.model_dump(mode="json") for p in h] for h in cutouts],
    }


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(MeasurementCreate, cmd)
    project, sheet = _sheet(uow, cmd)
    if sheet["superseded_by_id"] is not None:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "Measure on the sheet's latest revision")
    _check_item(uow, project["id"], p.boq_item_id)
    vps = takeoff_repo.viewports_of(uow.session, uow.caller.org_id, sheet["id"])
    vp = _viewport(vps, p.viewport_id, [(q.x, q.y) for q in p.points])
    row: dict[str, Any] = {
        "geometry": p.geometry,
        "coords": _coords(p.points, p.cutouts),
        "depth": p.depth,
        "height": p.height,
    }
    got = _quantity(row, vp, aspect_of(sheet))
    mid = new_id()
    takeoff_repo.markup_insert(
        uow.session,
        row
        | {
            "id": mid,
            "org": uow.caller.org_id,
            "project": project["id"],
            "sheet": sheet["id"],
            "item": p.boq_item_id,
            "deduct": p.deduct,
            "qty": got.qty,
            "unit": got.unit,
            "viewport": None if vp is None else vp["id"],
            "label": p.label,
            "review_state": "CONFIRMED",
        },
    )
    _reapply(uow, cmd, project["id"], [p.boq_item_id])
    m = takeoff_repo.markup_get(uow.session, uow.caller.org_id, project["id"], mid)
    assert m is not None
    return CommandResult(measurement_body(m), 201, "takeoff_markup", mid, {"geometry": p.geometry})


def _locked_measurement(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    m = takeoff_repo.markup_lock(
        uow.session, uow.caller.org_id, project["id"], _kit.uuid_of(cmd, "measurement_id")
    )
    if m is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(m["version"]), cmd.expected_version)
    return project, m


def _update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(MeasurementPatch, cmd)
    project, m = _locked_measurement(uow, cmd)
    changed = patch.model_dump(exclude_unset=True)
    if "review_state" in changed and changed["review_state"] is None:
        raise ShasmiError(ProblemType.VALIDATION, "review_state can't be cleared")
    if "boq_item_id" in changed:
        _check_item(uow, project["id"], patch.boq_item_id)
    org = uow.caller.org_id
    sheet = takeoff_repo.sheet_get(uow.session, org, project["id"], m["sheet_id"])
    assert sheet is not None
    coords = dict(m["coords"])
    if "points" in changed:
        coords["points"] = [q.model_dump(mode="json") for q in patch.points]
    if "cutouts" in changed:
        coords["cutouts"] = [[q.model_dump(mode="json") for q in h] for h in patch.cutouts]
    row = m | {k: changed[k] for k in ("label", "depth", "height") if k in changed} | {"coords": coords}
    row["item"] = changed["boq_item_id"] if "boq_item_id" in changed else m["boq_item_id"]
    row["review_state"] = changed.get("review_state") or m["review_state"]
    if "points" in changed and "review_state" not in changed and m["review_state"] != "CONFIRMED":
        row["review_state"] = "CONFIRMED"  # redrawing it on the new revision is the review
    vps = takeoff_repo.viewports_of(uow.session, org, sheet["id"])
    keep = m["viewport_id"] if any(v["id"] == m["viewport_id"] for v in vps) else None
    vp = (
        _viewport(vps, keep, _pts(coords["points"]))
        if "points" in changed or keep is None
        else (next(v for v in vps if v["id"] == keep))
    )
    got = _quantity(row, vp, aspect_of(sheet))
    row |= {"qty": got.qty, "unit": got.unit, "viewport": None if vp is None else vp["id"]}
    takeoff_repo.markup_set(uow.session, org, row)
    _reapply(uow, cmd, project["id"], [m["boq_item_id"], changed.get("boq_item_id", m["boq_item_id"])])
    out = takeoff_repo.markup_get(uow.session, org, project["id"], m["id"])
    assert out is not None
    return CommandResult(measurement_body(out), 200, "takeoff_markup", m["id"], {"fields": sorted(changed)})


def _delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project, m = _locked_measurement(uow, cmd)
    takeoff_repo.markup_set(
        uow.session,
        uow.caller.org_id,
        m | {"item": m["boq_item_id"], "viewport": m["viewport_id"], "deleted_at": uow.now()},
    )
    _reapply(uow, cmd, project["id"], [m["boq_item_id"]])
    body = measurement_body(m | {"version": int(m["version"]) + 1})
    return CommandResult(body, 200, "takeoff_markup", m["id"], {"op": "delete"})


# ---- apply, export, tool sets, models -------------------------------------------------------------
def _apply(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    body = _kit.parse(ApplyQuantities, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    payload: dict[str, object] = {
        "item_ids": [str(i) for i in body.item_ids],
        "command": cmd.model_dump(mode="json"),
    }
    job = uow.enqueue("TAKEOFF_APPLY", payload, project_id=project["id"])
    return CommandResult(job_body(uow, job, "TAKEOFF_APPLY"), 200, "job", job, {"items": len(body.item_ids)})


def _export(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    body = _kit.parse(ExportAsk, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    job = uow.enqueue("TAKEOFF_EXPORT", {"format": body.format}, project_id=project["id"])
    return CommandResult(job_body(uow, job, "TAKEOFF_EXPORT"), 202, "job", job, {"format": body.format})


def _toolsets(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    body = _kit.parse(ToolSets, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    org = uow.caller.org_id
    _, version = takeoff_repo.toolsets_get(uow.session, org, project["id"])
    expect_version(version, cmd.expected_version)
    sets = {name: [t.model_dump(mode="json") for t in tools] for name, tools in body.sets.items()}
    ids = [new_id() for _ in sets]
    takeoff_repo.toolsets_replace(
        uow.session,
        {
            "org": org,
            "project": project["id"],
            "by": uow.caller.user_id,
            "now": uow.now(),
            "version": version + 1,
        },
        sets,
        ids,
    )
    rows, _ = takeoff_repo.toolsets_get(uow.session, org, project["id"])
    return CommandResult(toolsets_body(rows), 200, "takeoff_tool_sets", project["id"], {"sets": len(sets)})


def _model(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(FileUpload, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    mid = _kit.uuid_of(cmd, "model_id")
    kind = "DWG" if p.file_name.lower().endswith(".dwg") else "IFC"
    row = {
        "id": mid,
        "org": uow.caller.org_id,
        "project": project["id"],
        "kind": kind,
        "file_name": p.file_name,
        "key": p.source_key,
        "sha": p.sha256,
        "size": p.size_bytes,
        "by": uow.caller.user_id,
        "at": uow.now(),
    }
    takeoff_repo.model_insert(uow.session, row)
    body = {
        "id": str(mid),
        "kind": kind,
        "file_name": p.file_name,
        "size_bytes": p.size_bytes,
        "status": "STORED",
        "created_at": uow.now().isoformat(),
    }
    return CommandResult(body, 201, "model_file", mid, {"kind": kind})


# registry-allow-duplicate: every module's register() has this shape; the commands differ
def register(bus: CommandBus) -> None:
    """Register the takeoff commands."""
    edit = "takeoff.edit"
    bus.register("takeoff.drawing.upload", 1, permission=edit, handler=_upload_drawing)
    bus.register("takeoff.sheet.update", 1, permission=edit, handler=_update_sheet)
    bus.register("takeoff.sheet.revise", 1, permission=edit, handler=_revise)
    bus.register("takeoff.measurement.create", 1, permission=edit, handler=_create)
    bus.register("takeoff.measurement.update", 1, permission=edit, handler=_update)
    bus.register("takeoff.measurement.delete", 1, permission=edit, handler=_delete)
    bus.register("takeoff.quantities.apply", 1, permission="boq.qty.edit", handler=_apply)
    bus.register("takeoff.export", 1, permission="project.read", handler=_export)
    bus.register("takeoff.toolsets.set", 1, permission=edit, handler=_toolsets)
    bus.register("takeoff.model.upload", 1, permission=edit, handler=_model)
