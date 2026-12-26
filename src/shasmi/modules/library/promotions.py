"""Library promotions: propose a project resource's rate for the company library (the MASTER project).

A promotion is an approval request (RATE_PROMOTION) on the MASTER project. It pins the resource by a hash
of its fields, rate and whole recipe tree; a later change marks it STALE (library commands call
`mark_stale`), and approving re-checks the pin. Proposing needs library.rate.propose and net-cost access
to the source project; deciding needs library.rate.approve (CRITICAL: an aal2 session with a recent code)
and four eyes, re-checked by the DB guard trigger.

Approving copies the resource into the library by code: it replaces the library resource of that code
(its old rate goes to rate_history) and brings any recipe child the library lacks. Children the library
already has keep their library rates, so a complex resource's library rate can differ from the proposed
one; the response shows both.
"""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from shasmi.adapters.db import approval_repo, library_repo, project_repo, resource_repo
from shasmi.core.canon import canon_json
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.approvals.schemas import Decide, Reason
from shasmi.modules.boq.pricing import reprice
from shasmi.modules.library.copy import How, Side, copy_resources
from shasmi.modules.library.schemas import Promotion, PromotionCreate
from shasmi.modules.notifications.events import Subject, Verdict, emit_decided, emit_requested
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["FIELDS", "mark_stale", "promotion_body", "register"]

FIELDS = {"proposed_rate": "NET_COST", "library_rate": "NET_COST"}


def _tree(rows: dict[UUID, dict[str, Any]], lines: dict[UUID, list[Any]], rid: UUID) -> list[Any]:
    r = rows[rid]
    head = [r["resource_code"], r["resource_kind"], r["category"], r["description"], r["unit"],
            format(r["base_rate"], "f"), r["currency"], format(r["per"], "f")]  # fmt: skip
    return head + [
        [
            ln["child_code"],
            ln["formula_expr"],
            format(ln["wastage_pct"], "f"),
            _tree(rows, lines, ln["child_resource_id"]),
        ]
        for ln in lines.get(rid, ())
    ]


def _pins(uow: UnitOfWork, project: UUID) -> dict[UUID, str]:
    """The pin of every live resource of a project (one read of resources and recipes)."""
    s, org = uow.session, uow.caller.org_id
    rows = {r["id"]: r for r in library_repo.project_resources(s, org, project)}
    lines: dict[UUID, list[Any]] = {}
    for ln in library_repo.project_recipes(s, org, project):
        lines.setdefault(ln["parent_resource_id"], []).append(ln)
    return {rid: hashlib.sha256(canon_json(_tree(rows, lines, rid))).hexdigest() for rid in rows}


def mark_stale(uow: UnitOfWork, project: UUID) -> None:
    """After a resource change in `project`: waiting promotions whose resource moved become STALE."""
    pending = library_repo.promotions_pending_from(uow.session, uow.caller.org_id, project)
    if not pending:
        return
    pins = _pins(uow, project)
    stale = [p["id"] for p in pending if pins.get(p["subject_id"]) != p["subject_hash"]]
    library_repo.promotions_set_stale(uow.session, uow.caller.org_id, stale)


def promotion_body(uow: UnitOfWork, pid: UUID, allowed: frozenset[str]) -> dict[str, Any]:
    """A promotion as the API returns it (rates left out without net-cost access); 404 when hidden."""
    row = library_repo.promotion_get(uow.session, uow.caller.org_id, pid)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return _kit.dump(Promotion, row, FIELDS, allowed)


def _master(uow: UnitOfWork) -> dict[str, Any]:
    row = library_repo.master_project(uow.session, uow.caller.org_id)
    if row is None:
        raise ShasmiError(
            ProblemType.VALIDATION, "There is no company library", "create a MASTER project for the library"
        )
    return row


def _rev(uow: UnitOfWork, project: UUID) -> int:
    return project_repo.change_next_rev(uow.session, uow.caller.org_id, project) - 1


def _create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(PromotionCreate, cmd)
    uow.require("cost.net.read", uow.project(p.project_id))
    master = _master(uow)
    if master["id"] == p.project_id:
        raise ShasmiError(ProblemType.VALIDATION, "This resource is already in the library")
    s, org, me = uow.session, uow.caller.org_id, uow.caller.user_id
    source = _kit.open_project(uow, p.project_id, editing=False)
    res = resource_repo.resource_get(s, org, source["id"], p.resource_id)
    if res is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    pending = library_repo.promotions_pending_from(s, org, source["id"])
    if any(row["subject_id"] == res["id"] for row in pending):
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This resource is already waiting for approval")
    aid = new_id()
    library_repo.promotion_insert(
        s,
        {"id": aid, "org": org, "project": master["id"], "resource": res["id"],
         "hash": _pins(uow, source["id"])[res["id"]], "by": me, "at": uow.now(), "reason": p.reason,
         "source": source["id"], "code": res["resource_code"], "rate": res["base_rate"]},
    )  # fmt: skip
    approval_repo.contributors_insert(s, org, aid, [me])
    label = str(res["resource_code"])
    emit_requested(uow, cmd, Subject("LIBRARY_RATE", aid, None, label), "library.rate.approve")
    body = {"rev": _rev(uow, master["id"]), "promotion": promotion_body(uow, aid, d.field_classes)}
    return CommandResult(body, 201, "approval_request", aid, {"resource_code": res["resource_code"]})


def _open(uow: UnitOfWork, cmd: Command) -> dict[str, Any]:
    row = library_repo.promotion_get(
        uow.session, uow.caller.org_id, _kit.uuid_of(cmd, "promotion_id"), lock=True
    )
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if row["state"] != "SUBMITTED":
        raise ShasmiError(ProblemType.CONFLICT_STALE_VERSION, f"This request is {row['state'].lower()}")
    return row


def _decide(uow: UnitOfWork, row: dict[str, Any], state: str, reason: str | None, selfish: bool) -> None:
    v = {
        "state": state,
        "by": uow.caller.user_id,
        "at": uow.now(),
        "reason": reason,
        "self_approved": selfish,
    }
    refused = approval_repo.approval_decide(uow.session, uow.caller.org_id, row["id"], v)
    if refused is not None:
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "You can't decide this request", refused)


def _told(uow: UnitOfWork, cmd: Command, row: dict[str, Any], verdict: Verdict) -> None:
    emit_decided(uow, cmd, Subject("LIBRARY_RATE", row["id"], None, str(row["resource_code"])), verdict)


def _approve(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(Decide, cmd)
    row = _open(uow, cmd)
    s, org, me = uow.session, uow.caller.org_id, uow.caller.user_id
    if p.self_approve and p.reason is None:
        raise ShasmiError(ProblemType.VALIDATION, "Self-approval needs a reason")
    mine = me == row["requested_by"] or me in approval_repo.contributors(s, org, row["id"])
    if mine and not p.self_approve:
        raise ShasmiError(
            ProblemType.AUTHZ_DENIED,
            "You proposed this rate",
            "ask someone else, or self-approve with a reason",
        )
    source = _kit.open_project(uow, row["project_id"], editing=False)
    master = _kit.open_project(uow, row["master_id"])
    if _pins(uow, source["id"]).get(row["resource_id"]) != row["subject_hash"]:
        raise ShasmiError(
            ProblemType.CONFLICT_STALE_VERSION, "The resource changed after this request", "propose it again"
        )
    _decide(uow, row, "APPROVED", p.reason, mine)
    _told(uow, cmd, row, Verdict(row["requested_by"], True, p.reason))
    code = row["resource_code"]
    if row["library_resource_id"] is not None:
        library_repo.rate_history_insert(
            s,
            {"id": new_id(), "org": org, "resource": row["library_resource_id"], "rate": row["library_rate"],
             "valid_from": uow.now().astimezone(ZoneInfo(master["time_zone"])).date(), "source": "PROMOTION",
             "note": f"rate before promotion {row['id']}"},
        )  # fmt: skip
    copied = copy_resources(
        uow, Side(source["id"], source["currency"]), Side(master["id"], master["currency"]), [code],
        How(overwrite_codes=frozenset({code})),
    )  # fmt: skip
    change = Change(
        f"Approved library rate {code}", {"promotion": str(row["id"])}, resources=(copied.ids[code],)
    )
    rev = _kit.record_change(uow, cmd, master["id"], change)
    reprice(uow, master)
    body = {"rev": rev, "promotion": promotion_body(uow, row["id"], d.field_classes)}
    detail = {"state": "APPROVED", "self_approved": mine, "reason": p.reason, "added": copied.added}
    return CommandResult(body, 200, "approval_request", row["id"], detail)


def _reject(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(Reason, cmd)
    row = _open(uow, cmd)
    _decide(uow, row, "REJECTED", p.reason, False)
    _told(uow, cmd, row, Verdict(row["requested_by"], False, p.reason))
    body = {"rev": _rev(uow, row["master_id"]), "promotion": promotion_body(uow, row["id"], d.field_classes)}
    return CommandResult(body, 200, "approval_request", row["id"], {"state": "REJECTED", "reason": p.reason})


# registry-allow-duplicate: three registrations like markups.register; the commands differ
def register(bus: CommandBus) -> None:
    """Promotion commands (org level: the library belongs to the company)."""
    bus.register("library.promotion.create", 1, permission="library.rate.propose", handler=_create)
    bus.register("library.promotion.approve", 1, permission="library.rate.approve", handler=_approve)
    bus.register("library.promotion.reject", 1, permission="library.rate.approve", handler=_reject)
