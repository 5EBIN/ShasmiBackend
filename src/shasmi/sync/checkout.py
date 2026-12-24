"""Checkout leases (ADR 0004 point 3; sync checklist A2, SG11).

Offline editing of a cloud-linked project needs a live lease on the project (or a BOQ subtree). One live
lease per scope; a lapsed lease is released when someone takes a new one. The lease records the project
rev and root versions the device starts from (ABA guard). It never lasts past the device's offline grace.
A lease grants nothing by itself: every replayed command is still authorised on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from shasmi.adapters.sync import repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.audit import AuditEntry
from shasmi.platform.ids import new_id
from shasmi.platform.uow import Caller, Runtime, UnitOfWork, transaction

__all__ = ["DEFAULT_LEASE", "CheckoutRequest", "Lease", "acquire", "live_device", "release", "renew"]

DEFAULT_LEASE = timedelta(days=14)  # capped by the device's grace_until


@dataclass(frozen=True, slots=True)
class Lease:
    """A live checkout lease."""

    id: UUID
    project_id: UUID
    device_id: UUID
    scope_node_id: UUID | None
    base_rev: int
    base_versions: dict[str, int]
    lease_expires_at: datetime


@dataclass(frozen=True, slots=True)
class CheckoutRequest:
    """What the device asks to check out. `permission` is the edit key the calling route requires."""

    project_id: UUID
    device_id: UUID
    permission: str
    scope_node_id: UUID | None = None
    ttl: timedelta = DEFAULT_LEASE


def live_device(uow: UnitOfWork, device_id: UUID) -> dict[str, Any]:
    """The caller's own device row, locked; 403 if unknown, someone else's, revoked or past grace."""
    d = repo.device_get(uow.session, uow.caller.org_id, device_id)
    if d is None or d["user_id"] != uow.caller.user_id:
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Unknown device")
    if d["revoked_at"] is not None:
        raise ShasmiError(ProblemType.AUTHN_REQUIRED, "This device was signed out")
    if uow.now() >= d["grace_until"]:
        raise ShasmiError(ProblemType.AUTHN_REQUIRED, "Offline time is up", "sign in online to continue")
    return d


def _audit(uow: UnitOfWork, action: str, lease_id: UUID, device: UUID) -> None:
    c = uow.caller
    uow.audit(AuditEntry(action, c.kind, c.user_id, "checkout", lease_id, {"device_id": device}))


def acquire(rt: Runtime, caller: Caller, req: CheckoutRequest) -> Lease:
    """Take the lease for offline work; 409 conflict/locked when another device holds the scope."""
    project_id, device_id, scope_node_id = req.project_id, req.device_id, req.scope_node_id

    def run(uow: UnitOfWork) -> Lease:
        uow.require(req.permission, uow.project(project_id))
        d = live_device(uow, device_id)
        org, now = uow.caller.org_id, uow.now()
        base = repo.project_base(uow.session, org, project_id)
        if base is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        repo.checkout_release_expired(uow.session, org, project_id, scope_node_id, now)
        lease = Lease(
            id=new_id(),
            project_id=project_id,
            device_id=device_id,
            scope_node_id=scope_node_id,
            base_rev=int(base["rev"]),
            base_versions={str(project_id): int(base["version"])},
            lease_expires_at=min(now + req.ttl, d["grace_until"]),
        )
        row = {"id": lease.id, "org": org, "project": project_id, "device": device_id,
               "scope": scope_node_id, "base_rev": lease.base_rev, "base_versions": lease.base_versions,
               "expires": lease.lease_expires_at}  # fmt: skip
        if not repo.checkout_insert(uow.session, row):
            raise ShasmiError(ProblemType.CONFLICT_LOCKED, "Another device has this checked out")
        _audit(uow, "sync.checkout", lease.id, device_id)
        return lease

    return transaction(rt, caller, run, commit=True)


def renew(
    rt: Runtime, caller: Caller, *, checkout_id: UUID, device_id: UUID, ttl: timedelta = DEFAULT_LEASE
) -> datetime:
    """Extend a live lease held by this device (online check-in); 409 if it already lapsed."""

    def run(uow: UnitOfWork) -> datetime:
        d = live_device(uow, device_id)
        now = uow.now()
        expires = min(now + ttl, d["grace_until"])
        row = {
            "org": uow.caller.org_id,
            "id": checkout_id,
            "device": device_id,
            "now": now,
            "expires": expires,
        }
        if not repo.checkout_renew(uow.session, row):
            raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This checkout has lapsed", "check out again")
        return expires

    return transaction(rt, caller, run, commit=True)


def release(rt: Runtime, caller: Caller, *, checkout_id: UUID, device_id: UUID) -> None:
    """Give the lease back after the last upload. Releasing twice is a no-op."""

    def run(uow: UnitOfWork) -> None:
        live_device(uow, device_id)
        if repo.checkout_release(uow.session, uow.caller.org_id, checkout_id, device_id, uow.now()):
            _audit(uow, "sync.checkin", checkout_id, device_id)

    transaction(rt, caller, run, commit=True)
