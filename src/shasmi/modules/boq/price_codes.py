"""Price codes (track T10): one stored rate many items take, so changing it reprices them all.

An item on a price code is priced at the code's rate as a plug rate in the item's own category (see
`pricing._item`); its own pricing inputs stay as they were and come back when it leaves the code. Every
command logs one change event naming the items it moved, and reprices the project in the same
transaction, so cached rates never disagree with the code (AGENTS invariants 4, 5).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo, depth_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.commands import node_scope
from shasmi.modules.boq.depth import ItemPriceCode, PriceCode, PriceCodeCreate, PriceCodePatch
from shasmi.modules.boq.pricing import reprice
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["price_code_body", "register"]


def price_code_body(uow: UnitOfWork, project: UUID, pc: UUID) -> dict[str, Any]:
    """A price code as the API returns it (also after removal, from its last row)."""
    row = depth_repo.price_code_get(uow.session, uow.caller.org_id, project, pc)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return _kit.dump(PriceCode, row)


def _answer(uow: UnitOfWork, project: dict[str, Any], rev: int, body: dict[str, Any]) -> dict[str, Any]:
    priced = reprice(uow, project)
    return {"rev": rev, "price_code": body, "repriced_items": len(priced.items)}


def _locked(uow: UnitOfWork, cmd: Command, pc: UUID | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id)
    code = pc or _kit.uuid_of(cmd, "price_code_id")
    row = depth_repo.price_code_get(uow.session, uow.caller.org_id, project["id"], code, lock=True)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return project, row


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(PriceCodeCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    pid = new_id()
    row = p.model_dump() | {"id": pid, "org": uow.caller.org_id, "project": project["id"]}
    if not depth_repo.price_code_insert(uow.session, row):
        raise ShasmiError(ProblemType.VALIDATION, "This price code is already used", p.code)
    rev = _kit.record_change(uow, cmd, project["id"], Change(f"Added price code {p.code}", {"op": "create"}))
    body = _answer(uow, project, rev, price_code_body(uow, project["id"], pid))
    return CommandResult(body, 201, "price_code", pid)


def _update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(PriceCodePatch, cmd)
    project, row = _locked(uow, cmd)
    expect_version(int(row["version"]), cmd.expected_version)
    changed = patch.model_dump(exclude_unset=True)
    for k in ("description", "rate"):
        if k in changed and changed[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    s, org = uow.session, uow.caller.org_id
    depth_repo.price_code_update(s, org, row["id"], row | changed)
    items = depth_repo.price_code_items(s, org, row["id"])
    change = Change(f"Changed price code {row['code']}", {k: row[k] for k in changed}, tuple(items))
    rev = _kit.record_change(uow, cmd, project["id"], change)
    body = _answer(uow, project, rev, price_code_body(uow, project["id"], row["id"]))
    return CommandResult(body, 200, "price_code", row["id"])


def _delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project, row = _locked(uow, cmd)
    expect_version(int(row["version"]), cmd.expected_version)
    s, org = uow.session, uow.caller.org_id
    if uses := len(depth_repo.price_code_items(s, org, row["id"])):
        raise ShasmiError(ProblemType.VALIDATION, "This price code is still used", f"{uses} items use it")
    body = price_code_body(uow, project["id"], row["id"])
    depth_repo.price_code_tombstone(s, org, row["id"], uow.now())
    change = Change(f"Removed price code {row['code']}", {"row": {k: row[k] for k in body if k in row}})
    rev = _kit.record_change(uow, cmd, project["id"], change)
    return CommandResult(_answer(uow, project, rev, body), 200, "price_code", row["id"])


def _assign(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(ItemPriceCode, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    s, org = uow.session, uow.caller.org_id
    node = boq_repo.node_lock(s, org, project["id"], _kit.uuid_of(cmd, "node_id"))
    if node is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if node["node_type"] != "ITEM":
        raise ShasmiError(ProblemType.VALIDATION, "Only items take a price code")
    expect_version(int(node["version"]), cmd.expected_version)
    before = depth_repo.item_price_code(s, org, node["id"])
    shown = p.price_code_id or before
    if shown is None:
        raise ShasmiError(ProblemType.VALIDATION, "This item is not on a price code")
    if (
        p.price_code_id is not None
        and depth_repo.price_code_get(s, org, project["id"], p.price_code_id) is None
    ):
        raise ShasmiError(ProblemType.VALIDATION, "price_code_id is not a price code of this project")
    v = {"project": project["id"], "node": node["id"], "code": p.price_code_id, "at": uow.now()}
    depth_repo.item_price_code_set(s, org, v)
    summary = "Put item on a price code" if p.price_code_id else "Took item off its price code"
    inverse = {"price_code_id": None if before is None else str(before)}
    rev = _kit.record_change(uow, cmd, project["id"], Change(summary, inverse, (node["id"],)))
    body = _answer(uow, project, rev, price_code_body(uow, project["id"], shown))
    return CommandResult(body, 200, "boq_node", node["id"])


def register(bus: CommandBus) -> None:
    """Register the price code commands."""
    bus.register("price_code.create", 1, permission="boq.rate.edit", handler=_create)
    bus.register("price_code.update", 1, permission="boq.rate.edit", handler=_update)
    bus.register("price_code.delete", 1, permission="boq.rate.edit", handler=_delete)
    bus.register("price_code.assign", 1, permission="boq.rate.edit", handler=_assign, resource=node_scope)
