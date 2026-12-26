"""Crews (track T10): a set of labour and plant resources with an output per hour or per day.

A crew prices through its own complex resource (migration 0024): the members are its recipe lines
(coefficient = how many of each) and its `per` is the crew's output, so its rate is the cost of one unit
of output, split by category from the members, and a worksheet uses it like any other resource. The
engine costs it unchanged. Hours and durations come out of the same build-up (`modules.boq.hours`).

Members are labour (L) or plant (P) resources measured in the crew's own period (hours for a crew with
output per HOUR, days for one per DAY), so a crew's cost and time are in one unit and nothing is converted
silently (AGENTS invariant 2: units are checked).
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from shasmi.adapters.db import depth_repo, resource_repo
from shasmi.core.money import D
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.depth import Crew, CrewCreate, CrewMember, CrewPatch
from shasmi.modules.boq.pricing import reprice
from shasmi.modules.order import key_after
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["DAY_UNITS", "HOUR_UNITS", "crew_body", "crew_rows", "period_of", "register"]

HOUR_UNITS = frozenset({"h", "hr", "hrs", "hour", "hours"})
DAY_UNITS = frozenset({"d", "day", "days"})
_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-/]*$")  # the crew's resource code (library ResCode)


def period_of(unit: str | None) -> str | None:
    """HOUR or DAY when a unit measures time in hours or days, else None."""
    u = (unit or "").strip().lower()
    return "HOUR" if u in HOUR_UNITS else "DAY" if u in DAY_UNITS else None


def crew_rows(uow: UnitOfWork, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Crew rows with their members, as the API returns them."""
    members: dict[UUID, list[dict[str, Any]]] = {}
    for m in depth_repo.crew_members(uow.session, uow.caller.org_id, [r["id"] for r in rows]):
        members.setdefault(m["crew_id"], []).append({"resource_id": m["resource_id"], "count": m["count"]})
    return [_kit.dump(Crew, r | {"members": members.get(r["id"], [])}) for r in rows]


def crew_body(uow: UnitOfWork, project: UUID, crew: UUID) -> dict[str, Any]:
    """One crew as the API returns it."""
    row = depth_repo.crew_get(uow.session, uow.caller.org_id, project, crew)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return crew_rows(uow, [row])[0]


def _check(uow: UnitOfWork, project: dict[str, Any], v: dict[str, Any], own: UUID | None) -> None:
    if D(v["output_qty"]) <= 0:
        raise ShasmiError(ProblemType.VALIDATION, "A crew's output must be above zero")
    seen: set[UUID] = set()
    for m in v["members"]:
        rid = m.resource_id
        if rid in seen or rid == own:
            raise ShasmiError(
                ProblemType.VALIDATION, "A resource is in this crew twice, or is the crew itself"
            )
        seen.add(rid)
        if D(m.count) <= 0:
            raise ShasmiError(ProblemType.VALIDATION, "A member's count must be above zero")
        res = resource_repo.resource_get(uow.session, uow.caller.org_id, project["id"], rid)
        if res is None:
            raise ShasmiError(ProblemType.VALIDATION, "A member is not a resource of this project")
        if res["category"] not in {"L", "P"}:
            raise ShasmiError(ProblemType.VALIDATION, "Crew members are labour (L) or plant (P) resources")
        if period_of(res["unit"]) != v["per"]:
            word = "hours" if v["per"] == "HOUR" else "days"
            raise ShasmiError(
                ProblemType.VALIDATION,
                f"Crew members of a crew per {v['per'].lower()} are measured in {word}",
                res["resource_code"],
            )


def _write_recipe(
    uow: UnitOfWork, project: dict[str, Any], rid: UUID, crew: UUID, members: list[CrewMember]
) -> None:
    """Rewrite the crew resource's recipe lines and the crew's member rows from `members`."""
    s, org = uow.session, uow.caller.org_id
    resource_repo.resource_tombstone_recipe(s, org, rid, uow.now())
    keys = [str(r["sort_key"]) for r in resource_repo.recipe_keys(s, org, rid)]
    for m in members:
        key = key_after(keys, keys[-1] if keys else None)
        keys.append(key)
        resource_repo.recipe_insert(
            s,
            {"id": new_id(), "org": org, "project": project["id"], "parent": rid, "child": m.resource_id,
             "formula_expr": format(D(m.count), "f"), "wastage_pct": 0, "sort_key": key},
        )  # fmt: skip
    triples = [(new_id(), m.resource_id, m.count) for m in members]
    depth_repo.crew_members_replace(
        s, org, {"project": project["id"], "crew": crew, "members": triples}, uow.now()
    )


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(CrewCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    if not _CODE.match(p.code):
        raise ShasmiError(ProblemType.VALIDATION, "A crew code uses letters, digits and _ . - / only")
    v = p.model_dump() | {"members": p.members}
    _check(uow, project, v, None)
    s, org = uow.session, uow.caller.org_id
    rid, cid = new_id(), new_id()
    resource = {"id": rid, "org": org, "project": project["id"], "resource_code": p.code,
                "resource_kind": "COMPLEX", "category": "L", "description": p.name, "unit": p.output_unit,
                "base_rate": 0, "currency": project["currency"], "per": p.output_qty}  # fmt: skip
    if not resource_repo.resource_insert(s, resource):
        raise ShasmiError(ProblemType.VALIDATION, "This code is already used by a resource", p.code)
    row = {"id": cid, "org": org, "project": project["id"], "code": p.code, "name": p.name,
           "output_qty": p.output_qty, "output_unit": p.output_unit, "per": p.per,
           "resource_id": rid}  # fmt: skip
    if not depth_repo.crew_insert(s, row):
        raise ShasmiError(ProblemType.VALIDATION, "This crew code is already used", p.code)
    _write_recipe(uow, project, rid, cid, p.members)
    rev = _kit.record_change(
        uow, cmd, project["id"], Change(f"Added crew {p.code}", {"op": "create"}, resources=(rid,))
    )
    reprice(uow, project)
    return CommandResult(crew_body(uow, project["id"], cid), 201, "crew", cid, {"rev": rev})


def _update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(CrewPatch, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    s, org = uow.session, uow.caller.org_id
    row = depth_repo.crew_get(s, org, project["id"], _kit.uuid_of(cmd, "crew_id"), lock=True)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(row["version"]), cmd.expected_version)
    changed = patch.model_dump(exclude_unset=True)
    for k in ("name", "output_qty", "output_unit", "per"):
        if k in changed and changed[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    before = crew_rows(uow, [row])[0]
    members = (
        patch.members if "members" in changed else [CrewMember.model_validate(m) for m in before["members"]]
    )
    v = row | changed | {"members": members}
    _check(uow, project, v, row["resource_id"])
    depth_repo.crew_update(s, org, row["id"], v)
    res = resource_repo.resource_get(s, org, project["id"], row["resource_id"], lock=True)
    assert res is not None
    resource_repo.resource_update(
        s, org, res["id"], res | {"description": v["name"], "unit": v["output_unit"], "per": v["output_qty"]}
    )
    _write_recipe(uow, project, res["id"], row["id"], members)
    inverse = {k: before[k] for k in changed}
    change = Change(f"Changed crew {row['code']}", inverse, resources=(res["id"],))
    rev = _kit.record_change(uow, cmd, project["id"], change)
    reprice(uow, project)
    return CommandResult(crew_body(uow, project["id"], row["id"]), 200, "crew", row["id"], {"rev": rev})


def register(bus: CommandBus) -> None:
    """Register the crew commands."""
    bus.register("crew.create", 1, permission="ra.edit", handler=_create)
    bus.register("crew.update", 1, permission="ra.edit", handler=_update)
