"""Worksheet line commands (ra.edit, checked on the item's bill): an item's rate build-up.
A copy can also switch the item to WORKSHEET pricing (price_by_worksheet), which needs boq.rate.edit too.

Each line has its own `per` (wireframe decision); the item's pricing mode decides whether the build-up
is the rate (WORKSHEET, RATE_ONLY) or is kept beside a typed rate. Formulas are parsed by the engine,
which also refuses an unknown resource or variable (422). Every command reprices the project.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo, project_repo, resource_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.commands import node_scope
from shasmi.modules.boq.pricing import changes_body, reprice
from shasmi.modules.library.copy import Side, copy_resources
from shasmi.modules.order import key_after, key_for
from shasmi.modules.ra.schemas import Line, LineCreate, LinePatch, WorksheetCopy
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["PLANNED_COMMANDS", "register", "worksheet_body"]

# Planned in Sprint 2 S0: S2 built and registered ra.worksheet.copy, so none is left.
PLANNED_COMMANDS: tuple[str, ...] = ()
_COPIED = ("line_type", "var_name", "label", "formula_expr", "wastage_pct", "per")


def worksheet_body(uow: UnitOfWork, item: UUID) -> list[dict[str, Any]]:
    """An item's worksheet lines as the API returns them."""
    return _kit.dump_rows(Line, resource_repo.lines_of(uow.session, uow.caller.org_id, item))


def _item(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id)
    node = boq_repo.node_lock(uow.session, uow.caller.org_id, project["id"], _kit.uuid_of(cmd, "node_id"))
    if node is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if node["node_type"] != "ITEM":
        raise ShasmiError(ProblemType.VALIDATION, "Only items have a worksheet")
    return project, node


def _check(uow: UnitOfWork, project: UUID, line_type: str, v: dict[str, Any]) -> None:
    if line_type == "RESOURCE":
        if v.get("resource_id") is None or v.get("formula_expr") is None:
            raise ShasmiError(ProblemType.VALIDATION, "A resource line needs resource_id and formula_expr")
        if resource_repo.resource_get(uow.session, uow.caller.org_id, project, v["resource_id"]) is None:
            raise ShasmiError(ProblemType.VALIDATION, "resource_id is not a resource of this project")
    elif line_type == "VARIABLE":
        if v.get("var_name") is None or v.get("formula_expr") is None:
            raise ShasmiError(ProblemType.VALIDATION, "A variable line needs var_name and formula_expr")
    elif v.get("resource_id") is not None:
        raise ShasmiError(ProblemType.VALIDATION, "Only resource lines name a resource")
    for k in ("wastage_pct", "per"):
        if k in v and v[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")


def _answer(
    uow: UnitOfWork, cmd: Command, project: dict[str, Any], change: Change, d: Decision
) -> dict[str, Any]:
    """Log, reprice and answer with the item's worksheet (change.nodes[0]); the handler picks `line`."""
    rev = _kit.record_change(uow, cmd, project["id"], change)
    changes = changes_body(reprice(uow, project), d.field_classes)
    return {"rev": rev, "lines": worksheet_body(uow, change.nodes[0]), "changes": changes}


def _with_line(body: dict[str, Any], line: UUID) -> dict[str, Any]:
    return body | {"line": next((ln for ln in body["lines"] if ln["id"] == str(line)), None)}


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(LineCreate, cmd)
    project, item = _item(uow, cmd)
    values = p.model_dump(exclude={"after_id", "first"})
    values["wastage_pct"], values["per"] = p.wastage_pct or 0, p.per or 1
    _check(uow, project["id"], p.line_type, values)
    s, org = uow.session, uow.caller.org_id
    lid = new_id()
    key = key_for(resource_repo.line_keys(s, org, item["id"]), p.after_id, p.first)
    row = values | {"id": lid, "org": org, "project": project["id"], "item": item["id"], "sort_key": key}
    resource_repo.line_insert(s, row)
    change = Change("Added a worksheet line", {"op": "create", "line": str(lid)}, (item["id"],))
    return CommandResult(_with_line(_answer(uow, cmd, project, change, d), lid), 201, "worksheet_line", lid)


def _line(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    project, item = _item(uow, cmd)
    line = resource_repo.line_get(uow.session, uow.caller.org_id, item["id"], _kit.uuid_of(cmd, "line_id"))
    if line is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(line["version"]), cmd.expected_version)
    return project, item, line


def _update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(LinePatch, cmd)
    project, item, line = _line(uow, cmd)
    changed = patch.model_dump(exclude_unset=True)
    merged = line | changed
    _check(uow, project["id"], line["line_type"], merged | {k: v for k, v in changed.items() if v is None})
    resource_repo.line_update(uow.session, uow.caller.org_id, line["id"], merged)
    change = Change("Changed a worksheet line", {k: line[k] for k in changed}, (item["id"],))
    body = _with_line(_answer(uow, cmd, project, change, d), line["id"])
    return CommandResult(body, 200, "worksheet_line", line["id"])


def _delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project, item, line = _line(uow, cmd)
    resource_repo.line_tombstone(uow.session, uow.caller.org_id, line["id"], uow.now())
    change = Change("Removed a worksheet line", {"row": line}, (item["id"],))
    body = _with_line(_answer(uow, cmd, project, change, d), line["id"])
    return CommandResult(body, 200, "worksheet_line", line["id"])


def _source(uow: UnitOfWork, cmd: Command, p: WorksheetCopy, here: dict[str, Any]) -> dict[str, Any]:
    """The project the build-up is copied from: this one, or another the caller can read net cost in."""
    if p.from_project_id is None or p.from_project_id == here["id"]:
        return here
    uow.require("cost.net.read", uow.project(p.from_project_id))
    row = project_repo.project_get(uow.session, uow.caller.org_id, p.from_project_id)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return row


def _copy(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(WorksheetCopy, cmd)
    project, item = _item(uow, cmd)
    src = _source(uow, cmd, p, project)
    s, org = uow.session, uow.caller.org_id
    node = boq_repo.node_get(s, org, src["id"], p.from_node_id)
    if node is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if node["node_type"] != "ITEM" or node["id"] == item["id"]:
        raise ShasmiError(ProblemType.VALIDATION, "Copy from another item")
    lines = resource_repo.lines_of(s, org, node["id"])
    ids: dict[str, UUID] = {}
    added: list[str] = []
    if src["id"] != project["id"]:
        codes = {ln["resource_code"] for ln in lines if ln["resource_code"] is not None}
        copied = copy_resources(
            uow, Side(src["id"], src["currency"]), Side(project["id"], project["currency"]), codes
        )
        ids, added = copied.ids, copied.added
    if p.mode == "REPLACE":
        for old in resource_repo.lines_of(s, org, item["id"]):
            resource_repo.line_tombstone(s, org, old["id"], uow.now())
    keys = [str(k["sort_key"]) for k in resource_repo.line_keys(s, org, item["id"])]
    for ln in lines:
        keys.append(key_after(keys, keys[-1] if keys else None))
        rid = ids.get(ln["resource_code"], ln["resource_id"]) if ln["resource_code"] else None
        row = {k: ln[k] for k in _COPIED} | {"resource_id": rid}
        resource_repo.line_insert(
            s,
            row
            | {
                "id": new_id(),
                "org": org,
                "project": project["id"],
                "item": item["id"],
                "sort_key": keys[-1],
            },
        )
    inverse: dict[str, Any] = {"op": "copy", "from": str(node["id"]), "added": added}
    summary = f"Copied a build-up ({len(lines)} lines, {p.mode.lower()})"
    if p.price_by_worksheet and item["pricing_mode"] != "WORKSHEET":
        uow.require("boq.rate.edit", uow.bill(item["id"]), write=True)
        boq_repo.node_set_pricing(s, org, item["id"], item | {"pricing_mode": "WORKSHEET"})
        inverse["pricing_mode"] = item["pricing_mode"]
        summary += " and priced the item by its build-up"
    change = Change(summary, inverse, (item["id"],))
    body = _answer(uow, cmd, project, change, d)
    return CommandResult(body, 200, "boq_node", item["id"], {"from": str(node["id"]), "mode": p.mode})


def register(bus: CommandBus) -> None:
    """Register the worksheet commands."""
    for type_, handler in (
        ("ra.line.create", _create),
        ("ra.line.update", _update),
        ("ra.line.delete", _delete),
        ("ra.worksheet.copy", _copy),
    ):
        bus.register(type_, 1, permission="ra.edit", handler=handler, resource=node_scope)
