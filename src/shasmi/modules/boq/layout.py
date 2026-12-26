"""Print layout and cost codes (track T10).

The print layout is bill pagination for prints (one per project): page breaks before chosen nodes, page
totals carried to a collection at the end of each bill, and a summary page of the bills (see
`modules.reports.paging`). Cost codes are a seam: company codes by activity, phase, discipline or other,
and a project's links from items and resources to them, stored and listed but not yet reported by.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from shasmi.adapters.db import depth_repo, resource_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.boq.depth import CostCode, CostCodeCreate, CostCodeLinks, PrintLayout
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["VERSION_KEY", "layout_body", "register"]

VERSION_KEY = "_version"  # carried in a command body so the route can send it as the ETag, then dropped
_SETTINGS = ("page_totals", "collection_pages", "summary_page", "rows_per_page")


def layout_body(uow: UnitOfWork, project: UUID) -> tuple[dict[str, Any], int]:
    """The project's print layout as the API returns it, and its version: 1 for the default layout before
    one is set, so the first save is If-Match "1" like any other version (the stored row starts at 2)."""
    row = depth_repo.print_layout_get(uow.session, uow.caller.org_id, project)
    if row is None:
        return PrintLayout().model_dump(mode="json"), 1
    data = {k: v for k, v in dict(row["settings"]).items() if k in _SETTINGS}
    body = PrintLayout.model_validate(data | {"page_breaks": list(row["page_breaks"])}).model_dump(
        mode="json"
    )
    return body, int(row["version"])


def _set_layout(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(PrintLayout, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    s, org = uow.session, uow.caller.org_id
    before, version = layout_body(uow, project["id"])
    expect_version(version, cmd.expected_version)
    if p.collection_pages and not p.page_totals:
        raise ShasmiError(ProblemType.VALIDATION, "Collection pages add up page totals: turn page totals on")
    breaks = list(dict.fromkeys(p.page_breaks))
    if depth_repo.live_node_count(s, org, project["id"], breaks) != len(breaks):
        raise ShasmiError(ProblemType.VALIDATION, "A page break is not before a live node of this project")
    settings = p.model_dump(include=set(_SETTINGS))
    who = {"user": uow.caller.user_id, "at": uow.now()}
    depth_repo.print_layout_set(s, org, project["id"], {"settings": settings, "breaks": breaks} | who)
    _kit.record_change(uow, cmd, project["id"], Change("Changed print layout", {"layout": before}))
    body, new = layout_body(uow, project["id"])
    return CommandResult(body | {VERSION_KEY: new}, 200, "print_layout", project["id"])


def _create_cost_code(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(CostCodeCreate, cmd)
    s, org = uow.session, uow.caller.org_id
    if p.parent_id is not None:
        parent = depth_repo.cost_code_get(s, org, p.parent_id)
        if parent is None or parent["scheme"] != p.scheme:
            raise ShasmiError(ProblemType.VALIDATION, "parent_id is not a cost code of the same scheme")
    cid = new_id()
    if not depth_repo.cost_code_insert(s, p.model_dump() | {"id": cid, "org": org}):
        raise ShasmiError(ProblemType.VALIDATION, "This cost code is already used in its scheme", p.code)
    row = depth_repo.cost_code_get(s, org, cid)
    assert row is not None
    return CommandResult(_kit.dump(CostCode, row), 201, "cost_code", cid)


def _set_links(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(CostCodeLinks, cmd)
    project = _kit.open_project(uow, cmd.project_id)
    s, org = uow.session, uow.caller.org_id
    expect_version(depth_repo.cost_code_links_version(s, org, project["id"]), cmd.expected_version)
    codes = {ln.cost_code_id for ln in p.links}
    if any(depth_repo.cost_code_get(s, org, c) is None for c in codes):
        raise ShasmiError(ProblemType.VALIDATION, "A link names a cost code this company doesn't have")
    nodes = [ln.node_id for ln in p.links if ln.node_id is not None]
    if depth_repo.live_node_count(s, org, project["id"], list(set(nodes))) != len(set(nodes)):
        raise ShasmiError(ProblemType.VALIDATION, "A link names a node that is not live in this project")
    for ln in p.links:
        if (ln.node_id is None) == (ln.resource_id is None):
            raise ShasmiError(ProblemType.VALIDATION, "Each link names one node or one resource")
        if ln.resource_id is not None and (
            resource_repo.resource_get(s, org, project["id"], ln.resource_id) is None
        ):
            raise ShasmiError(ProblemType.VALIDATION, "A link names a resource that is not in this project")
    rows = [ln.model_dump() | {"id": new_id()} for ln in p.links]
    depth_repo.cost_code_links_replace(s, org, project["id"], rows, uow.now())
    _kit.record_change(uow, cmd, project["id"], Change("Changed cost code links", {"op": "replace"}))
    version = depth_repo.cost_code_links_version(s, org, project["id"])
    body = p.model_dump(mode="json") | {VERSION_KEY: version}
    return CommandResult(body, 200, "cost_code_links", project["id"])


def register(bus: CommandBus) -> None:
    """Register the print layout and cost code commands."""
    for type_, key, handler in (
        ("print_layout.set", "boq.structure.edit", _set_layout),
        ("costcode.create", "costcode.manage", _create_cost_code),
        ("costcode.links.set", "boq.structure.edit", _set_links),
    ):
        bus.register(type_, 1, permission=key, handler=handler)
