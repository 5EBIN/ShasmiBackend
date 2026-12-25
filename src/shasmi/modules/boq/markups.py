"""Markup schedule commands (markup.edit): add, change and remove rules; each one reprices the project.

A rule's `compound` switch (migration 0005) says whether its percentage is taken on net cost or on net
cost plus the markups above it. New projects start from the MASTER project's rules (projects module).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from shasmi.adapters.db import boq_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.pricing import changes_body, reprice
from shasmi.modules.boq.schemas import Markup, MarkupCreate, MarkupPatch
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["register", "rule_body"]


def rule_body(uow: UnitOfWork, project: UUID, rule: UUID) -> dict[str, Any] | None:
    """A live rule as the API returns it."""
    row = boq_repo.markup_get(uow.session, uow.caller.org_id, project, rule)
    return None if row is None else _kit.dump(Markup, row)


def _answer(uow: UnitOfWork, project: dict[str, Any], rule: UUID, rev: int, d: Decision) -> dict[str, Any]:
    changes = changes_body(reprice(uow, project), d.field_classes)
    return {"rev": rev, "rule": rule_body(uow, project["id"], rule), "changes": changes}


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(MarkupCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    if p.scope_node_id is not None:
        node = boq_repo.node_get(uow.session, uow.caller.org_id, project["id"], p.scope_node_id)
        if node is None or node["node_type"] == "NOTE":
            raise ShasmiError(ProblemType.VALIDATION, "scope_node_id is not a bill, level or item here")
    rid = new_id()
    boq_repo.markup_insert(
        uow.session, p.model_dump() | {"id": rid, "org": uow.caller.org_id, "project": project["id"]}
    )
    rev = _kit.record_change(uow, cmd, project["id"], Change(f"Added markup {p.label}", {"op": "create"}))
    body = _answer(uow, project, rid, rev, d)
    return CommandResult(body, 201, "markup_rule", rid)


def _locked_rule(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id)
    rule = boq_repo.markup_get(uow.session, uow.caller.org_id, project["id"], _kit.uuid_of(cmd, "rule_id"))
    if rule is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    expect_version(int(rule["version"]), cmd.expected_version)
    return project, rule


def _update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    patch = _kit.parse(MarkupPatch, cmd)
    project, rule = _locked_rule(uow, cmd)
    changed = patch.model_dump(exclude_unset=True)
    for k in ("label", "value", "sort_order", "compound"):
        if k in changed and changed[k] is None:
            raise ShasmiError(ProblemType.VALIDATION, f"{k} can't be cleared")
    boq_repo.markup_update(uow.session, uow.caller.org_id, rule["id"], rule | changed)
    change = Change(f"Changed markup {rule['label']}", {k: rule[k] for k in changed})
    body = _answer(uow, project, rule["id"], _kit.record_change(uow, cmd, project["id"], change), d)
    return CommandResult(body, 200, "markup_rule", rule["id"])


def _delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project, rule = _locked_rule(uow, cmd)
    boq_repo.markup_tombstone(uow.session, uow.caller.org_id, rule["id"], uow.now())
    change = Change(f"Removed markup {rule['label']}", {"row": rule})
    body = _answer(uow, project, rule["id"], _kit.record_change(uow, cmd, project["id"], change), d)
    return CommandResult(body, 200, "markup_rule", rule["id"])


def register(bus: CommandBus) -> None:
    """Register the markup commands."""
    bus.register("boq.markup.create", 1, permission="markup.edit", handler=_create)
    bus.register("boq.markup.update", 1, permission="markup.edit", handler=_update)
    bus.register("boq.markup.delete", 1, permission="markup.edit", handler=_delete)
