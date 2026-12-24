"""Project commands: create (copying the company markup template), update settings, archive, exchange rates.

Every handler runs inside CommandBus.dispatch: the permission is already checked, the handler writes
inputs, reprices when an input of the price moved, appends the change event and never commits.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo, project_repo
from shasmi.adapters.db._unique import insert_unique
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.pricing import NET_COST_FIELDS, changes_body, reprice
from shasmi.modules.projects.schemas import (
    DB_TO_WIRE,
    WIRE_TO_DB,
    FxRate,
    FxRateCreate,
    FxRatePatch,
    Project,
    ProjectCreate,
    ProjectPatch,
    rename,
)
from shasmi.platform.authz.decide import Decision
from shasmi.platform.authz.grants import Resource
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["PRICE_SETTINGS", "project_body", "register"]

PRICE_SETTINGS = frozenset(
    {"currency", "rounding_rate_dp", "rounding_amount_dp", "round_rate_before_amt", "rounding_mode"}
)


def project_body(uow: UnitOfWork, project: UUID, allowed: frozenset[str]) -> dict[str, Any]:
    """The project as the API returns it."""
    row = project_repo.project_get(uow.session, uow.caller.org_id, project)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return _kit.dump(Project, rename(row, DB_TO_WIRE), NET_COST_FIELDS, allowed)


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(ProjectCreate, cmd)
    s, c = uow.session, uow.caller
    pid, now = new_id(), uow.now()
    template = project_repo.master_markups(s, c.org_id)  # read before the new project exists
    row = rename(p.model_dump(), WIRE_TO_DB) | {"id": pid, "org": c.org_id, "by": c.user_id, "at": now}
    if not insert_unique(s, project_repo.INSERT, row):
        raise ShasmiError(ProblemType.VALIDATION, "This project code is already used", p.code)
    for m in template:
        boq_repo.markup_insert(
            s, dict(m) | {"id": new_id(), "org": c.org_id, "project": pid, "scope_node_id": None}
        )
    _kit.record_change(uow, cmd, pid, Change("Created project", {"op": "create"}))
    body = {"project": project_body(uow, pid, d.field_classes), "copied_markups": len(template)}
    return CommandResult(body, 201, "project", pid, {"code": p.code})


def _update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(ProjectPatch, cmd)
    current = _kit.open_project(uow, cmd.project_id, editing=False)
    expect_version(int(current["version"]), cmd.expected_version)
    changed = rename(patch.model_dump(exclude_unset=True), WIRE_TO_DB)
    required = {"code", "name", "currency", "time_zone", "rounding_rate_dp", "rounding_amount_dp",
                "round_rate_before_amt", "rounding_mode"}  # fmt: skip
    if any(changed.get(k, 0) is None for k in required):
        raise ShasmiError(
            ProblemType.VALIDATION,
            "These settings can't be cleared",
            ", ".join(sorted(required & {k for k, v in changed.items() if v is None})),
        )
    if current["locked_at"] is not None and PRICE_SETTINGS & changed.keys():
        raise ShasmiError(
            ProblemType.CONFLICT_LOCKED, "This estimate is locked", "currency and rounding can't change"
        )
    merged = dict(current) | changed
    s, org = uow.session, uow.caller.org_id
    if not project_repo.project_update(s, org, current["id"], merged):
        raise ShasmiError(ProblemType.VALIDATION, "This project code is already used")
    inverse = {k: current[k] for k in changed}
    rev = _kit.record_change(uow, cmd, current["id"], Change("Changed project settings", inverse))
    body: dict[str, Any] = {"rev": rev, "project": project_body(uow, current["id"], d.field_classes)}
    if PRICE_SETTINGS & changed.keys():
        fresh = project_repo.project_lock(s, org, current["id"])
        assert fresh is not None
        body["changes"] = changes_body(reprice(uow, fresh), d.field_classes)
        body["project"] = project_body(uow, current["id"], d.field_classes)
    return CommandResult(body, 200, "project", current["id"], {"fields": sorted(changed)})


def _archive(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    current = _kit.open_project(uow, cmd.project_id, editing=False)
    project_repo.project_archive(uow.session, uow.caller.org_id, current["id"], uow.now())
    rev = _kit.record_change(uow, cmd, current["id"], Change("Archived project", {"archived_at": None}))
    return CommandResult(
        {"rev": rev, "project": project_body(uow, current["id"], d.field_classes)},
        200,
        "project",
        current["id"],
    )


def _fx_body(uow: UnitOfWork, project: UUID, fx: UUID) -> dict[str, Any]:
    row = project_repo.fx_get(uow.session, uow.caller.org_id, project, fx)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return _kit.dump(FxRate, row)


def _fx_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(FxRateCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    if p.currency == project["currency"]:
        raise ShasmiError(ProblemType.VALIDATION, "That is the project currency")
    org = uow.caller.org_id
    fid = project_repo.fx_insert(
        uow.session, p.model_dump() | {"id": new_id(), "org": org, "p": project["id"]}
    )
    if fid is None:
        raise ShasmiError(ProblemType.VALIDATION, "This currency already has a rate", p.currency)
    rev = _kit.record_change(
        uow, cmd, project["id"], Change(f"Set {p.currency} rate", {"op": "create", "id": str(fid)})
    )
    changes = changes_body(reprice(uow, project), d.field_classes)
    return CommandResult(
        {"rev": rev, "rate": _fx_body(uow, project["id"], fid), "changes": changes}, 201, "fx_rate", fid
    )


def _fx_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(FxRatePatch, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    fid = _kit.uuid_of(cmd, "fx_id")
    s, org = uow.session, uow.caller.org_id
    row = project_repo.fx_get(s, org, project["id"], fid)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(row["version"]), cmd.expected_version)
    changed = p.model_dump(exclude_unset=True)
    if "rate" in changed and changed["rate"] is None:
        raise ShasmiError(ProblemType.VALIDATION, "A rate can't be cleared; remove it instead")
    project_repo.fx_update(s, org, fid, {k: row[k] for k in ("rate", "rate_date", "source")} | changed)
    rev = _kit.record_change(
        uow, cmd, project["id"], Change(f"Changed {row['currency']} rate", {k: row[k] for k in changed})
    )
    changes = changes_body(reprice(uow, project), d.field_classes)
    return CommandResult(
        {"rev": rev, "rate": _fx_body(uow, project["id"], fid), "changes": changes}, 200, "fx_rate", fid
    )


def _fx_delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project = _kit.open_project(uow, cmd.project_id)
    fid = _kit.uuid_of(cmd, "fx_id")
    s, org = uow.session, uow.caller.org_id
    row = project_repo.fx_get(s, org, project["id"], fid)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(row["version"]), cmd.expected_version)
    project_repo.fx_tombstone(s, org, fid, uow.now())
    rev = _kit.record_change(
        uow, cmd, project["id"], Change(f"Removed {row['currency']} rate", {"op": "delete", "row": row})
    )
    changes = changes_body(
        reprice(uow, project), d.field_classes
    )  # a resource still in that currency fails here (422)
    return CommandResult({"rev": rev, "changes": changes}, 200, "fx_rate", fid)


def register(bus: CommandBus) -> None:
    """Register the project commands."""
    bus.register("project.create", 1, permission="project.create", handler=_create, resource=_org)
    bus.register("project.update", 1, permission="project.edit", handler=_update)
    bus.register("project.archive", 1, permission="project.archive", handler=_archive)
    bus.register("project.fx.create", 1, permission="project.edit", handler=_fx_create)
    bus.register("project.fx.update", 1, permission="project.edit", handler=_fx_update)
    bus.register("project.fx.delete", 1, permission="project.edit", handler=_fx_delete)


def _org(uow: UnitOfWork, cmd: Command) -> Resource:
    return Resource(uow.caller.org_id)
