"""Resource commands (ra.edit, checked on the project): resources and complex-resource recipe lines.

Each command reprices the project: a resource's rate reaches every recipe above it and every item
whose worksheet uses it. Cycles and missing children are refused by the engine (422). A resource in
use by a live worksheet or recipe line can't be removed.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from shasmi.adapters.db import depth_repo, resource_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.pricing import NET_COST_FIELDS, changes_body, reprice
from shasmi.modules.library import promotions, template
from shasmi.modules.library.schemas import (
    RecipeLine,
    RecipeLineCreate,
    RecipeLinePatch,
    Resource,
    ResourceCreate,
    ResourcePatch,
)
from shasmi.modules.order import key_for
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["PLANNED_COMMANDS", "RESOURCE_FIELDS", "recipe_body", "register", "resource_body"]

# Planned in Sprint 2 S0: S2 built and registered them (promotions, template), so none is left.
PLANNED_COMMANDS: tuple[str, ...] = ()  # Sprint 3 T10 built library.versions (publish, price books)

RESOURCE_FIELDS = NET_COST_FIELDS | {"base_rate": "NET_COST"}


def resource_body(
    uow: UnitOfWork, project: UUID, rid: UUID, allowed: frozenset[str]
) -> dict[str, Any] | None:
    """A live resource as the API returns it."""
    row = resource_repo.resource_get(uow.session, uow.caller.org_id, project, rid)
    return None if row is None else _kit.dump(Resource, row, RESOURCE_FIELDS, allowed)


def recipe_body(uow: UnitOfWork, rid: UUID) -> list[dict[str, Any]]:
    """A resource's recipe lines as the API returns them."""
    return _kit.dump_rows(RecipeLine, resource_repo.recipe_lines(uow.session, uow.caller.org_id, rid))


def _answer(uow: UnitOfWork, project: dict[str, Any], rid: UUID, rev: int, d: Decision) -> dict[str, Any]:
    changes = changes_body(reprice(uow, project), d.field_classes)
    promotions.mark_stale(uow, project["id"])
    body = resource_body(uow, project["id"], rid, d.field_classes)
    lines = recipe_body(uow, rid) if body is not None and "NET_COST" in d.field_classes else None
    return {"rev": rev, "resource": body, "lines": lines, "changes": changes}


def _resource(
    uow: UnitOfWork, cmd: Command, key: str = "resource_id"
) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id)
    row = resource_repo.resource_get(
        uow.session, uow.caller.org_id, project["id"], _kit.uuid_of(cmd, key), lock=True
    )
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if depth_repo.is_crew_resource(uow.session, uow.caller.org_id, row["id"]):
        raise ShasmiError(ProblemType.VALIDATION, "This resource is a crew", "change it on the crew (T10)")
    return project, row


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(ResourceCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    if p.resource_kind == "COMPLEX" and p.base_rate is not None:
        raise ShasmiError(ProblemType.VALIDATION, "A complex resource's rate comes from its recipe")
    rid = new_id()
    row = p.model_dump() | {"id": rid, "org": uow.caller.org_id, "project": project["id"]}
    row["base_rate"], row["per"] = p.base_rate or 0, p.per or 1
    if not resource_repo.resource_insert(uow.session, row):
        raise ShasmiError(ProblemType.VALIDATION, "This resource code is already used", p.resource_code)
    rev = _kit.record_change(
        uow,
        cmd,
        project["id"],
        Change(f"Added resource {p.resource_code}", {"op": "create"}, resources=(rid,)),
    )
    return CommandResult(_answer(uow, project, rid, rev, d), 201, "resource", rid)


def _update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(ResourcePatch, cmd)
    project, row = _resource(uow, cmd)
    expect_version(int(row["version"]), cmd.expected_version)
    changed = patch.model_dump(exclude_unset=True)
    for k in ("resource_code", "category", "description", "unit", "base_rate", "per"):
        if k in changed and changed[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    if row["resource_kind"] == "COMPLEX" and "base_rate" in changed:
        raise ShasmiError(ProblemType.VALIDATION, "A complex resource's rate comes from its recipe")
    if not resource_repo.resource_update(uow.session, uow.caller.org_id, row["id"], row | changed):
        raise ShasmiError(ProblemType.VALIDATION, "This resource code is already used")
    change = Change(
        f"Changed resource {row['resource_code']}", {k: row[k] for k in changed}, resources=(row["id"],)
    )
    rev = _kit.record_change(uow, cmd, project["id"], change)
    return CommandResult(_answer(uow, project, row["id"], rev, d), 200, "resource", row["id"])


def _delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project, row = _resource(uow, cmd)
    expect_version(int(row["version"]), cmd.expected_version)
    uses = resource_repo.resource_uses(uow.session, uow.caller.org_id, row["id"])
    if uses:
        raise ShasmiError(
            ProblemType.VALIDATION, "This resource is still used", f"{uses} worksheet or recipe lines use it"
        )
    resource_repo.resource_tombstone(uow.session, uow.caller.org_id, row["id"], uow.now())
    change = Change(f"Removed resource {row['resource_code']}", {"row": row}, resources=(row["id"],))
    rev = _kit.record_change(uow, cmd, project["id"], change)
    return CommandResult(_answer(uow, project, row["id"], rev, d), 200, "resource", row["id"])


def _child(uow: UnitOfWork, project: dict[str, Any], parent: dict[str, Any], child: UUID) -> None:
    if child == parent["id"]:
        raise ShasmiError(ProblemType.VALIDATION, "A resource can't use itself")
    if resource_repo.resource_get(uow.session, uow.caller.org_id, project["id"], child) is None:
        raise ShasmiError(ProblemType.VALIDATION, "child_resource_id is not a resource of this project")


def _line_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(RecipeLineCreate, cmd)
    project, parent = _resource(uow, cmd)
    if parent["resource_kind"] != "COMPLEX":
        raise ShasmiError(ProblemType.VALIDATION, "Only a complex resource has recipe lines")
    _child(uow, project, parent, p.child_resource_id)
    s, org = uow.session, uow.caller.org_id
    key = key_for(resource_repo.recipe_keys(s, org, parent["id"]), p.after_id, p.first)
    lid = new_id()
    resource_repo.recipe_insert(
        s,
        {"id": lid, "org": org, "project": project["id"], "parent": parent["id"],
         "child": p.child_resource_id, "formula_expr": p.formula_expr, "wastage_pct": p.wastage_pct or 0,
         "sort_key": key},
    )  # fmt: skip
    change = Change(
        f"Added a line to {parent['resource_code']}",
        {"op": "create", "line": str(lid)},
        resources=(parent["id"],),
    )
    rev = _kit.record_change(uow, cmd, project["id"], change)
    return CommandResult(_answer(uow, project, parent["id"], rev, d), 201, "resource", parent["id"])


def _line(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    project, parent = _resource(uow, cmd)
    line = resource_repo.recipe_get(
        uow.session, uow.caller.org_id, parent["id"], _kit.uuid_of(cmd, "line_id")
    )
    if line is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(line["version"]), cmd.expected_version)
    return project, parent, line


def _line_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(RecipeLinePatch, cmd)
    project, parent, line = _line(uow, cmd)
    changed = patch.model_dump(exclude_unset=True)
    for k in ("child_resource_id", "formula_expr", "wastage_pct"):
        if k in changed and changed[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    if "child_resource_id" in changed:
        _child(uow, project, parent, changed["child_resource_id"])
    resource_repo.recipe_update(uow.session, uow.caller.org_id, line["id"], line | changed)
    change = Change(
        f"Changed a line of {parent['resource_code']}",
        {k: line[k] for k in changed},
        resources=(parent["id"],),
    )
    rev = _kit.record_change(uow, cmd, project["id"], change)
    return CommandResult(_answer(uow, project, parent["id"], rev, d), 200, "resource", parent["id"])


def _line_delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project, parent, line = _line(uow, cmd)
    resource_repo.recipe_tombstone(uow.session, uow.caller.org_id, line["id"], uow.now())
    change = Change(f"Removed a line of {parent['resource_code']}", {"row": line}, resources=(parent["id"],))
    rev = _kit.record_change(uow, cmd, project["id"], change)
    return CommandResult(_answer(uow, project, parent["id"], rev, d), 200, "resource", parent["id"])


def register(bus: CommandBus) -> None:
    """Register the resource commands."""
    for type_, handler in (
        ("library.resource.create", _create),
        ("library.resource.update", _update),
        ("library.resource.delete", _delete),
        ("library.recipe_line.create", _line_create),
        ("library.recipe_line.update", _line_update),
        ("library.recipe_line.delete", _line_delete),
    ):
        bus.register(type_, 1, permission="ra.edit", handler=handler)
    promotions.register(bus)
    template.register(bus)
