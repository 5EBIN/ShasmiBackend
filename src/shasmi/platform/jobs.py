"""Background jobs and the outbox relay (backend checklist T4).

Jobs are queued inside the command's transaction (`UnitOfWork.enqueue`), so they exist only if it
commits. A worker binds the org and the requesting user (RLS applies to workers too), claims with
`FOR UPDATE SKIP LOCKED` under a lease, re-checks the permission at run time (RT-09: a user who lost
the key after queueing gets a failed job, not a result), then finishes or schedules a retry.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from shasmi.adapters.db import command_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz.grants import Resource
from shasmi.platform.envelope import ActorKind
from shasmi.platform.uow import Caller, Runtime, UnitOfWork, transaction

__all__ = ["Job", "JobHandler", "claim", "publish_outbox", "run_claimed", "run_due"]

LEASE = timedelta(minutes=10)  # matches shasmi_worker's statement_timeout


@dataclass(frozen=True, slots=True)
class Job:
    """A claimed job."""

    id: UUID
    org_id: UUID
    project_id: UUID | None
    kind: str
    payload: Mapping[str, Any]
    requested_by: UUID
    attempts: int


def claim(uow: UnitOfWork, lease: timedelta = LEASE) -> Job | None:
    """Claim the next ready job requested by the bound user in the bound org."""
    now = uow.now()
    row = command_repo.job_claim(uow.session, uow.caller.org_id, uow.caller.user_id, now, now + lease)
    if row is None:
        return None
    payload = row["payload"] if isinstance(row["payload"], Mapping) else json.loads(row["payload"])
    return Job(row["id"], uow.caller.org_id, row["project_id"], row["kind"], payload, row["requested_by"],
               row["attempts"])  # fmt: skip


def run_claimed(
    uow: UnitOfWork, job: Job, permission: str, work: Callable[[UnitOfWork, Job], str | None],
    retry_in: timedelta = timedelta(minutes=1),
) -> str:  # fmt: skip
    """Re-check `permission`, run `work` (returns an optional result storage key) and record the end state.

    Returns DONE, FAILED or QUEUED (retry). The caller commits.
    """
    resource = uow.project(job.project_id) if job.project_id else Resource(job.org_id)
    row: dict[str, Any] = {"org": job.org_id, "id": job.id, "at": uow.now()}
    try:
        uow.require(permission, resource)
    except ShasmiError as exc:
        command_repo.job_finish(uow.session, row | {"status": "FAILED", "error": f"permission: {exc.title}"})
        return "FAILED"
    try:
        key = work(uow, job)
    except ShasmiError as exc:
        command_repo.job_finish(uow.session, row | {"status": "FAILED", "error": exc.title})
        return "FAILED"
    except Exception as exc:  # retried; error text carries the type only (no rates or personal data)
        status = "QUEUED" if job.attempts < 3 else "FAILED"
        command_repo.job_finish(
            uow.session,
            row | {"status": status, "error": type(exc).__name__, "run_after": uow.now() + retry_in},
        )
        return status
    command_repo.job_finish(uow.session, row | {"status": "DONE", "result_key": key})
    return "DONE"


def publish_outbox(
    uow: UnitOfWork, publish: Callable[[str, Mapping[str, Any]], None], limit: int = 100
) -> int:
    """Publish unpublished outbox rows of the bound org in order; the caller commits. Returns the count.

    At-least-once: if publishing fails part way, the published rows are still marked and the rest stay.
    Consumers dedupe on the event's `caused_by` (client_command_id).
    """
    rows = command_repo.outbox_pending(uow.session, uow.caller.org_id, limit)
    done: list[UUID] = []
    try:
        for r in rows:
            payload = r["payload"] if isinstance(r["payload"], Mapping) else json.loads(r["payload"])
            publish(r["topic"], payload)
            done.append(r["id"])
    finally:
        if done:
            command_repo.outbox_mark_published(uow.session, uow.caller.org_id, done, uow.now())
    return len(done)


@dataclass(frozen=True, slots=True)
class JobHandler:
    """How to run one job kind: the permission re-checked at run time and the work itself."""

    permission: str
    work: Callable[[UnitOfWork, Job], str | None]


def _run_one(uow: UnitOfWork, handlers: Mapping[str, JobHandler]) -> str | None:
    job = claim(uow)
    if job is None:
        return None
    h = handlers.get(job.kind)
    if h is None:
        command_repo.job_finish(
            uow.session,
            {"org": job.org_id, "id": job.id, "at": uow.now(), "status": "FAILED", "error": "unknown kind"},
        )
        return "FAILED"
    return run_claimed(uow, job, h.permission, h.work)


def run_due(rt: Runtime, handlers: Mapping[str, JobHandler], limit: int = 100) -> dict[str, int]:
    """One worker pass. `rt` must use the worker login (a member of shasmi_worker).

    Asks shasmi_priv.claimable_job_owners() which (org, requester) pairs have work (it reveals no
    payloads), then for each pair binds that org and user, exactly as a request would, so RLS and the
    membership check apply, and claims and runs one job in its own committed transaction. A requester
    who is no longer an active member is skipped (their jobs stay queued for an admin to cancel).
    """
    with rt.sessions.begin() as s:
        owners = command_repo.job_owners(s, rt.clock.now(), limit)
    counts: dict[str, int] = {}
    for org, user in owners:
        caller = Caller(org, user, kind=ActorKind.WORKER)
        try:
            status = transaction(rt, caller, lambda u: _run_one(u, handlers), commit=True)
        except ShasmiError as exc:
            if exc.problem_type is not ProblemType.AUTHZ_DENIED:
                raise
            status = "SKIPPED"
        if status is not None:
            counts[status] = counts.get(status, 0) + 1
    return counts
