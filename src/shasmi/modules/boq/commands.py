"""BOQ tree commands: bills, levels, items and notes; wording, quantity, pricing; move; remove.

BOQ keys are checked on the bill that holds the node (a BILL grant is enough), resolved through the
node and refused (404) when the node belongs to another project than the one in the path. Each
command reprices the project in its own transaction and returns the node and the price changes.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.pricing import NET_COST_FIELDS, changes_body, reprice
from shasmi.modules.boq.schemas import (
    BillCreate,
    Node,
    NodeCreate,
    NodeMove,
    NodePatch,
    PricingPatch,
    QtyPatch,
)
from shasmi.modules.order import key_for
from shasmi.platform.authz.decide import Decision
from shasmi.platform.authz.grants import Resource
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["NODE_FIELDS", "PLANNED_COMMANDS", "node_body", "node_scope", "register"]

# Planned in Sprint 2 S0 (routes answered 501); S1 built boq.recalc.request (shasmi.modules.boq.recalc).
PLANNED_COMMANDS: tuple[str, ...] = (
    "price_code.create",
    "price_code.update",
    "price_code.delete",
    "price_code.assign",
    "print_layout.set",
    "crew.create",
    "crew.update",
    "costcode.links.set",
    "costcode.create",
)  # Sprint 3 T0: track T10 (boq.depth)

NODE_FIELDS = NET_COST_FIELDS | {
    "plug_rate": "NET_COST",
    "lump_sum": "NET_COST",
    "rate_override": "NET_COST",
    "rate_override_basis": "NET_COST",
    "split_plug": "NET_COST",
}
CONTAINERS = frozenset({"BILL", "LEVEL", "SUBLEVEL"})
_PARENTS = {
    "LEVEL": {"BILL", "LEVEL"},
    "SUBLEVEL": {"LEVEL", "SUBLEVEL"},
    "ITEM": CONTAINERS,
    "NOTE": CONTAINERS,
}


def _scoped(uow: UnitOfWork, cmd: Command, key: str) -> Resource:
    r = uow.bill(_kit.uuid_of(cmd, key))
    if r.project_id != cmd.project_id:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return r


def node_scope(uow: UnitOfWork, cmd: Command) -> Resource:
    """The bill holding the command's target node (payload target `node_id`), in the command's project."""
    return _scoped(uow, cmd, "node_id")


def _parent_scope(uow: UnitOfWork, cmd: Command) -> Resource:
    return _scoped(uow, cmd, "parent_id")


def node_body(uow: UnitOfWork, project: UUID, node: UUID, allowed: frozenset[str]) -> dict[str, Any] | None:
    """A live node as the API returns it, or None when it was removed."""
    row = boq_repo.node_get(uow.session, uow.caller.org_id, project, node)
    return None if row is None else _kit.dump(Node, row, NODE_FIELDS, allowed)


def _live(uow: UnitOfWork, project: UUID, node: UUID) -> dict[str, Any]:
    row = boq_repo.node_lock(uow.session, uow.caller.org_id, project, node)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return row


def _place(uow: UnitOfWork, project: UUID, parent: UUID | None, after: UUID | None, first: bool) -> str:
    """A sort key: after `after` (a live sibling), first, or (neither) last."""
    rows = boq_repo.sibling_keys(uow.session, uow.caller.org_id, project, parent)
    return key_for(rows, after, first)


def _done(
    uow: UnitOfWork, cmd: Command, project: dict[str, Any], change: Change, d: Decision
) -> CommandResult:
    """Log the change, reprice, and answer with the node (change.nodes[0]) and the price changes."""
    node = change.nodes[0]
    rev = _kit.record_change(uow, cmd, project["id"], change)
    changes = changes_body(reprice(uow, project), d.field_classes)
    body = {"rev": rev, "node": node_body(uow, project["id"], node, d.field_classes), "changes": changes}
    return CommandResult(body, 200, "boq_node", node, {"summary": change.summary})


def _created(result: CommandResult) -> CommandResult:
    return replace(result, status_code=201)


def _create_bill(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(BillCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    nid = new_id()
    key = _place(uow, project["id"], None, p.after_id, p.first)
    boq_repo.node_insert(
        uow.session,
        {"id": nid, "org": uow.caller.org_id, "project": project["id"], "parent": None, "path": nid.hex,
         "sort_key": key, "node_type": "BILL", "ref_code": p.ref_code, "description": p.description,
         "unit": None, "qty": None},
    )  # fmt: skip
    return _created(_done(uow, cmd, project, Change("Added a bill", {"op": "create"}, (nid,)), d))


def _create_child(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(NodeCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    parent = _live(uow, project["id"], _kit.uuid_of(cmd, "parent_id"))
    if parent["node_type"] not in _PARENTS[p.node_type]:
        raise ShasmiError(
            ProblemType.VALIDATION, f"A {p.node_type.lower()} can't go under a {parent['node_type'].lower()}"
        )
    if p.node_type != "ITEM" and p.qty is not None:
        raise ShasmiError(ProblemType.VALIDATION, "Only items have a quantity")
    nid = new_id()
    key = _place(uow, project["id"], parent["id"], p.after_id, p.first)
    boq_repo.node_insert(
        uow.session,
        {"id": nid, "org": uow.caller.org_id, "project": project["id"], "parent": parent["id"],
         "path": f"{parent['path']}.{nid.hex}", "sort_key": key, "node_type": p.node_type,
         "ref_code": p.ref_code, "description": p.description, "unit": p.unit, "qty": p.qty},
    )  # fmt: skip
    change = Change(f"Added a {p.node_type.lower()}", {"op": "create"}, (nid,))
    return _created(_done(uow, cmd, project, change, d))


def _update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(NodePatch, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    node = _live(uow, project["id"], _kit.uuid_of(cmd, "node_id"))
    expect_version(int(node["version"]), cmd.expected_version)
    changed = patch.model_dump(exclude_unset=True)
    if "description" in changed and changed["description"] is None:
        raise ShasmiError(ProblemType.VALIDATION, "A description can't be cleared")
    if changed.get("status") is None and "status" in changed:
        raise ShasmiError(ProblemType.VALIDATION, "status can't be cleared")
    if "status" in changed and node["node_type"] != "ITEM":
        raise ShasmiError(ProblemType.VALIDATION, "Only items can be omitted")
    boq_repo.node_set_structure(uow.session, uow.caller.org_id, node["id"], node | changed)
    change = Change(
        "Changed wording" if "status" not in changed else "Changed status",
        {k: node[k] for k in changed},
        (node["id"],),
    )
    return _done(uow, cmd, project, change, d)


def _item(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id)
    node = _live(uow, project["id"], _kit.uuid_of(cmd, "node_id"))
    if node["node_type"] != "ITEM":
        raise ShasmiError(ProblemType.VALIDATION, "Only items are priced")
    expect_version(int(node["version"]), cmd.expected_version)
    return project, node


def _qty(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(QtyPatch, cmd)
    project, node = _item(uow, cmd)
    changed = patch.model_dump(exclude_unset=True)
    if "qty_source" in changed and changed["qty_source"] is None:
        raise ShasmiError(ProblemType.VALIDATION, "qty_source can't be cleared")
    boq_repo.node_set_qty(uow.session, uow.caller.org_id, node["id"], node | changed)
    return _done(
        uow, cmd, project, Change("Changed quantity", {k: node[k] for k in changed}, (node["id"],)), d
    )


_NOT_NULL = ("pricing_mode", "plug_category", "addition_pct", "ra_divisor")


def _check_pricing(v: dict[str, Any]) -> None:
    for k in _NOT_NULL:
        if v[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    if (v["rate_override"] is None) != (v["rate_override_basis"] is None):
        raise ShasmiError(ProblemType.VALIDATION, "A typed rate needs its basis, and a basis needs a rate")
    if v["pricing_mode"] == "PROVISIONAL" and (v["sum_kind"] is None or v["sum_amount"] is None):
        raise ShasmiError(ProblemType.VALIDATION, "A provisional item needs sum_kind and sum_amount")
    if v["sum_kind"] == "PS" and v["addition_pct"] != 0:
        raise ShasmiError(ProblemType.VALIDATION, "A provisional sum (PS) takes no percentage addition")


def _pricing(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(PricingPatch, cmd)
    project, node = _item(uow, cmd)
    changed = patch.model_dump(exclude_unset=True)
    replace_split = "split_plug" in changed
    split = changed.pop("split_plug", None)
    merged = node | changed
    _check_pricing(merged)
    s, org = uow.session, uow.caller.org_id
    boq_repo.node_set_pricing(s, org, node["id"], merged)
    inverse: dict[str, Any] = {k: node[k] for k in changed}
    if replace_split:
        current = boq_repo.node_get(s, org, project["id"], node["id"])
        inverse["split_plug"] = current["split_plug"] if current else None
        boq_repo.split_plug_replace(s, org, node["id"], dict(split or {}), uow.now())
    return _done(uow, cmd, project, Change("Changed pricing", inverse, (node["id"],)), d)


def _subtree_guard(node: dict[str, Any], parent: dict[str, Any] | None) -> None:
    if node["node_type"] == "BILL" and parent is not None:
        raise ShasmiError(ProblemType.VALIDATION, "A bill stays at the top level")
    if node["node_type"] != "BILL" and parent is None:
        raise ShasmiError(ProblemType.VALIDATION, "Only bills go at the top level")
    if parent is not None:
        if parent["node_type"] not in _PARENTS[node["node_type"]]:
            raise ShasmiError(ProblemType.VALIDATION, "That node can't hold this one")
        if parent["path"] == node["path"] or parent["path"].startswith(node["path"] + "."):
            raise ShasmiError(ProblemType.VALIDATION, "A node can't move under itself")


def _move(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(NodeMove, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    node = _live(uow, project["id"], _kit.uuid_of(cmd, "node_id"))
    parent = _live(uow, project["id"], p.parent_id) if p.parent_id else None
    _subtree_guard(node, parent)
    if parent is not None and p.parent_id != node["parent_id"]:
        uow.require("boq.structure.edit", uow.bill(parent["id"]))  # the target bill too
    key = _place(uow, project["id"], p.parent_id, p.after_id, p.first)
    new_path = f"{parent['path']}.{node['id'].hex}" if parent else node["id"].hex
    to = {"parent": p.parent_id, "sort_key": key, "old_path": node["path"], "new_path": new_path}
    boq_repo.node_move(uow.session, uow.caller.org_id, project["id"], node["id"], to)
    inverse = {"parent_id": node["parent_id"], "sort_key": node["sort_key"]}
    return _done(uow, cmd, project, Change("Moved", inverse, (node["id"],)), d)


def _delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project = _kit.open_project(uow, cmd.project_id)
    node = _live(uow, project["id"], _kit.uuid_of(cmd, "node_id"))
    expect_version(int(node["version"]), cmd.expected_version)
    s, org, now = uow.session, uow.caller.org_id, uow.now()
    ids = boq_repo.node_tombstone_subtree(s, org, project["id"], node["path"], now)
    rules = boq_repo.markup_tombstone_scoped(s, org, ids, now)
    inverse = {"removed_nodes": [str(i) for i in ids], "removed_markups": [str(r) for r in rules]}
    return _done(
        uow, cmd, project, Change("Removed", inverse, (node["id"], *[i for i in ids if i != node["id"]])), d
    )


def register(bus: CommandBus) -> None:
    """Register the BOQ tree commands."""
    bus.register("boq.bill.create", 1, permission="boq.structure.edit", handler=_create_bill)
    bus.register(
        "boq.node.create", 1, permission="boq.structure.edit", handler=_create_child, resource=_parent_scope
    )
    bus.register("boq.node.update", 1, permission="boq.structure.edit", handler=_update, resource=node_scope)
    bus.register("boq.node.move", 1, permission="boq.structure.edit", handler=_move, resource=node_scope)
    bus.register("boq.node.delete", 1, permission="boq.structure.edit", handler=_delete, resource=node_scope)
    bus.register("boq.item.qty", 1, permission="boq.qty.edit", handler=_qty, resource=node_scope)
    bus.register("boq.item.pricing", 1, permission="boq.rate.edit", handler=_pricing, resource=node_scope)
