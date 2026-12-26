"""Estimate lock: request (estimate.prepare), approve or reject (estimate.lock, CRITICAL so aal2), release.

The request pins the estimate by a hash of its change revision and gross total; any later change marks a
waiting request STALE (_kit.record_change). Four eyes: whoever changed the estimate can't approve it unless
the org is in SELF_APPROVE mode and they say so with a reason; the DB guard trigger re-checks all of this.
"""

from __future__ import annotations

import hashlib
from typing import Any, Final
from uuid import UUID

from shasmi.adapters.db import approval_repo, project_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._kit import Change
from shasmi.modules.approvals.schemas import Approval, Decide, Reason
from shasmi.modules.notifications.events import Subject, Verdict, emit_decided, emit_requested
from shasmi.modules.projects.commands import project_body
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult
from shasmi.platform.envelope import Command
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["approval_body", "register"]

KIND: Final = "ESTIMATE_LOCK"


def approval_body(uow: UnitOfWork, project: UUID, approval: UUID, *, lock: bool = False) -> dict[str, Any]:
    """An approval request as the API returns it (404 when not in this project)."""
    row = approval_repo.approval_get(uow.session, uow.caller.org_id, project, approval, lock=lock)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return _kit.dump(Approval, row)


def _pin(uow: UnitOfWork, project: dict[str, Any]) -> str:
    rev = project_repo.change_next_rev(uow.session, uow.caller.org_id, project["id"]) - 1
    return hashlib.sha256(f"{project['id']}:{rev}:{project['gross_total']}".encode()).hexdigest()


def _request(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    project = _kit.open_project(uow, cmd.project_id)
    org, pid = uow.caller.org_id, project["id"]
    if approval_repo.approval_pending(uow.session, org, pid, KIND) is not None:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "A lock request is already waiting for approval")
    aid, now = new_id(), uow.now()
    approval_repo.approval_insert(
        uow.session,
        {
            "id": aid, "org": org, "project": pid, "subject_type": KIND, "subject_id": pid,
            "subject_hash": _pin(uow, project), "subject_amount": project["gross_total"],
            "required_permission": "estimate.lock", "by": uow.caller.user_id, "at": now,
        },
    )  # fmt: skip
    people = {*approval_repo.project_contributors(uow.session, org, pid), uow.caller.user_id}
    approval_repo.contributors_insert(uow.session, org, aid, sorted(people, key=str))
    emit_requested(uow, cmd, Subject(KIND, aid, pid, str(project["name"])), "estimate.lock")
    return CommandResult({"approval": approval_body(uow, pid, aid)}, 201, "approval_request", aid)


def _open_request(uow: UnitOfWork, cmd: Command) -> tuple[dict[str, Any], dict[str, Any]]:
    project = _kit.open_project(uow, cmd.project_id)
    row = approval_repo.approval_get(
        uow.session, uow.caller.org_id, project["id"], _kit.uuid_of(cmd, "approval_id")
    )
    if row is None or row["subject_type"] != KIND:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    if row["state"] != "SUBMITTED":
        raise ShasmiError(ProblemType.CONFLICT_STALE_VERSION, f"This request is {row['state'].lower()}")
    if row["subject_hash"] != _pin(uow, project):
        raise ShasmiError(ProblemType.CONFLICT_STALE_VERSION, "The estimate changed after this request")
    return project, row


def _decide(uow: UnitOfWork, cmd: Command, approve: bool) -> CommandResult:
    project, row = _open_request(uow, cmd)
    org, pid, me = uow.caller.org_id, project["id"], uow.caller.user_id
    if approve:
        p = _kit.parse(Decide, cmd)
        if p.self_approve and p.reason is None:
            raise ShasmiError(ProblemType.VALIDATION, "Self-approval needs a reason")
        mine = me == row["requested_by"] or me in approval_repo.contributors(uow.session, org, row["id"])
        if mine and not p.self_approve:
            raise ShasmiError(
                ProblemType.AUTHZ_DENIED,
                "You changed this estimate",
                "ask someone else, or self-approve with a reason",
            )
        selfish, reason = mine, p.reason
    else:
        selfish, reason = False, _kit.parse(Reason, cmd).reason
    state = "APPROVED" if approve else "REJECTED"
    refused = approval_repo.approval_decide(
        uow.session, org, row["id"],
        {"state": state, "by": me, "at": uow.now(), "reason": reason, "self_approved": selfish},
    )  # fmt: skip
    if refused is not None:
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "You can't decide this request", refused)
    subject = Subject(KIND, row["id"], pid, str(project["name"]))
    emit_decided(uow, cmd, subject, Verdict(row["requested_by"], approve, reason))
    if approve:
        project_repo.project_set_locked(uow.session, org, pid, uow.now())
        _kit.record_change(uow, cmd, pid, Change("Locked the estimate", {"locked_at": None}))
    body = {"approval": approval_body(uow, pid, row["id"]), "project": project_body(uow, pid, frozenset())}
    detail = {"state": state, "self_approved": selfish, "reason": reason}
    return CommandResult(body, 200, "approval_request", row["id"], detail)


def _approve(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _decide(uow, cmd, approve=True)


def _reject(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    return _decide(uow, cmd, approve=False)


def _release(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(Reason, cmd)
    project = _kit.open_project(uow, cmd.project_id, editing=False)
    if project["locked_at"] is None:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This estimate isn't locked")
    pid = project["id"]
    project_repo.project_set_locked(uow.session, uow.caller.org_id, pid, None)
    change = Change(
        f"Released the estimate lock: {p.reason}", {"locked_at": project["locked_at"].isoformat()}
    )
    rev = _kit.record_change(uow, cmd, pid, change)
    body = {"rev": rev, "project": project_body(uow, pid, d.field_classes)}
    return CommandResult(body, 200, "project", pid, {"reason": p.reason})


def register(bus: CommandBus) -> None:
    """Approval and lock commands."""
    bus.register("approval.lock.request", 1, permission="estimate.prepare", handler=_request)
    bus.register("approval.lock.approve", 1, permission="estimate.lock", handler=_approve)
    bus.register("approval.lock.reject", 1, permission="estimate.lock", handler=_reject)
    bus.register("approval.lock.release", 1, permission="estimate.lock", handler=_release)
