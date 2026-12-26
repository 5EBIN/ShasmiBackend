"""Tender revisions: freeze the BOQ as a labelled snapshot, list and read revisions, diff two of them.

A snapshot copies every live node with its cached rates and totals (the engine keeps the caches equal to
their inputs after every command, AGENTS invariant 5), so freezing never reprices. It works on a locked
estimate too: freezing the tender that was just locked is the usual case.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from shasmi.adapters.db import revision_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules.revisions import alternatives
from shasmi.modules.revisions.schemas import Delta, Revision, RevisionCreate
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["REVISION_FIELDS", "deltas", "register", "revision_body"]

REVISION_FIELDS = {"net_total": "NET_COST"}
# Compared per item; `parent` means it moved to another bill or level.
_COMPARED = ("ref_code", "description", "unit", "status", "pricing_mode", "parent", "qty", "gross_unit_rate",
             "gross_total")  # fmt: skip
_SIDE = {"ref_code": "ref", "parent": "parent"}


def revision_body(uow: UnitOfWork, project: UUID, revision: UUID, allowed: frozenset[str]) -> dict[str, Any]:
    """A revision as the API returns it (net total only with net cost); 404 if it isn't this project's."""
    row = revision_repo.revision_get(uow.session, uow.caller.org_id, project, revision)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return _kit.dump(Revision, row, REVISION_FIELDS, allowed)


def _delta(row: dict[str, Any]) -> dict[str, Any]:
    fields: list[str] = []
    if not row["had_old"]:
        change = "ADDED"
    elif not row["has_new"]:
        change = "REMOVED"
    else:
        change = "CHANGED"
        fields = [f for f in _COMPARED if row[f"old_{_SIDE.get(f, f)}"] != row[f"new_{_SIDE.get(f, f)}"]]
    out: dict[str, Any] = {"node_id": row["node_id"], "ref": row["ref"], "change": change, "fields": fields}
    for side in ("old", "new"):
        if row["had_old" if side == "old" else "has_new"]:
            for f in ("qty", "gross_unit_rate", "gross_total"):
                out[f"{side}_{f}"] = row[f"{side}_{f}"]
    return Delta.model_validate(out).model_dump(mode="json")


def deltas(
    uow: UnitOfWork, project: UUID, pair: tuple[UUID, UUID], *, limit: int, offset: int
) -> list[dict[str, Any]]:
    """One page of item deltas for (revision, against): the newer side first. Both must be this project's."""
    s, org = uow.session, uow.caller.org_id
    revision, against = pair
    new = revision_repo.revision_get(s, org, project, revision)
    old = revision_repo.revision_get(s, org, project, against)
    if new is None or old is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    snaps = (new["snapshot_id"], old["snapshot_id"])
    rows = revision_repo.diff_page(s, org, snaps, limit=limit, offset=offset)
    return [_delta(r) for r in rows]


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(RevisionCreate, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    s, org, pid = uow.session, uow.caller.org_id, project["id"]
    snap, rid, now = new_id(), new_id(), uow.now()
    rev = revision_repo.current_rev(s, org, pid)
    revision_repo.snapshot_insert(
        s,
        {"id": snap, "org": org, "project": pid, "rev": rev, "label": p.label,
         "tender_rev_no": revision_repo.tender_rev_next(s, org, pid), "net": project["net_total"],
         "gross": project["gross_total"], "by": uow.caller.user_id, "at": now},
    )  # fmt: skip
    revision_repo.snapshot_copy(s, org, pid, snap)
    revision_repo.snapshot_seal(s, org, snap)
    alternatives.freeze_detail(uow, pid, snap)  # Sprint 3 T1: build-ups and resources for the deep compare
    revision_repo.revision_insert(
        s,
        {"id": rid, "org": org, "project": pid, "snapshot": snap, "label": p.label, "note": p.note,
         "by": uow.caller.user_id, "at": now},
    )  # fmt: skip
    body = {"rev": rev, "revision": revision_body(uow, pid, rid, d.field_classes)}
    return CommandResult(body, 201, "boq_revision", rid, {"label": p.label})


# registry-allow-duplicate: one register() per module; the commands differ
def register(bus: CommandBus) -> None:
    """Register the revision commands."""
    bus.register("revision.snapshot.create", 1, permission="estimate.prepare", handler=_create)
    alternatives.register(bus)
