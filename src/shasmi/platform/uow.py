"""Unit of work: one transaction per command, the only place that commits (backend gate BK1).

Opening binds the tenant and caller to the transaction, then checks membership before anything else
runs, so a forged or stale org id gets 403 here and zero rows from RLS underneath (AU-05, AT-1).
The route or command bus calls `commit()` before building the response; leaving the block without
committing rolls back. `transaction()` retries the whole unit on serialization failure or deadlock.
"""

from __future__ import annotations

import random
import time as _time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from ipaddress import IPv4Address, IPv6Address
from types import TracebackType
from typing import Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from shasmi.adapters.db import authz_repo, command_repo
from shasmi.core.canon import canon_json
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform import audit
from shasmi.platform.authz.decide import Decision, Principal, decide, require_decision
from shasmi.platform.authz.grants import Resource
from shasmi.platform.authz.mfa import MfaOrg, MfaRequirement, resolve, subject_from_grants
from shasmi.platform.authz.policies import AccessContext
from shasmi.platform.authz.tiers import tier_audience
from shasmi.platform.db.tenancy import bind_aal, bind_tenant
from shasmi.platform.envelope import ActorKind, Event
from shasmi.platform.ids import new_id
from shasmi.ports.protocols import ClockPort

__all__ = ["DEFAULT_TIME_ZONE", "Caller", "PrincipalCache", "Runtime", "UnitOfWork", "transaction"]

DEFAULT_TIME_ZONE = "Asia/Dubai"  # orgs have no time zone column yet; projects do
_sleep = _time.sleep  # tests replace it
RETRY_SQLSTATES = frozenset({"40001", "40P01"})  # serialization failure, deadlock
LOCKED_SQLSTATE = "55P03"  # lock_not_available (lock_timeout)


@dataclass(frozen=True, slots=True)
class Caller:
    """The verified caller of one request or job. Built by platform.http or the worker, never from a body."""

    org_id: UUID
    user_id: UUID
    kind: ActorKind = ActorKind.USER
    aal: Literal["aal1", "aal2"] = "aal1"
    session_id: UUID | None = None
    device_id: UUID | None = None
    device_registered: bool = False
    offline: bool = False
    client_ip: IPv4Address | IPv6Address | None = None
    sub: str | None = None
    email: str | None = None
    request_id: str | None = None
    factor_verified_at: datetime | None = None  # last second-factor code (the recent check on admin changes)
    mfa_trusted: bool = False  # signed in on a device trusted for the company MFA rule


class PrincipalCache:
    """Grants and policies per (org, user, authz_epoch) for at most `ttl` seconds (RBAC design section 8).

    The epoch is read in every transaction, so any authz change misses the cache on the next request.
    """

    def __init__(self, ttl: float = 30.0, clock: Callable[[], float] = _time.monotonic) -> None:
        self._ttl, self._clock = ttl, clock
        self._items: dict[tuple[UUID, UUID, int], tuple[float, Principal]] = {}

    def get(self, org: UUID, user: UUID, epoch: int) -> Principal | None:
        """A fresh cached principal or None."""
        hit = self._items.get((org, user, epoch))
        return hit[1] if hit and self._clock() - hit[0] < self._ttl else None

    def put(self, p: Principal) -> None:
        """Store a principal under its epoch."""
        if p.user_id is not None:
            if len(self._items) > 10_000:
                self._items.clear()
            self._items[(p.org_id, p.user_id, p.authz_epoch)] = (self._clock(), p)


@dataclass(frozen=True, slots=True)
class Runtime:
    """What every unit of work needs from the app: the session factory, the clock and the grants cache."""

    sessions: sessionmaker[Session]
    clock: ClockPort
    cache: PrincipalCache | None = None


class UnitOfWork:
    """One transaction bound to one org and caller."""

    def __init__(self, rt: Runtime, caller: Caller) -> None:
        self._sessions, self.clock, self.caller, self._cache = rt.sessions, rt.clock, caller, rt.cache
        self._session: Session | None = None
        self._principal: Principal | None = None
        self._time_zones: dict[UUID, str] = {}
        self.committed = False
        self.support_scope: str | None = None
        self.audience: Literal["INTERNAL", "EXTERNAL"] = "INTERNAL"
        self.tier: str | None = None  # org_memberships.org_role (OWNER, ADMIN, ...); see authz.tiers
        self._device_registered: bool | None = None

    @property
    def session(self) -> Session:
        """The open SQLAlchemy session."""
        if self._session is None:
            raise RuntimeError("unit of work is not open")
        return self._session

    def __enter__(self) -> Self:
        s = self._sessions()
        s.begin()
        self._session = s
        c = self.caller
        bind_tenant(s, org_id=c.org_id, user_id=c.user_id, sub=c.sub, email=c.email)
        bind_aal(s, c.aal)
        if c.kind is ActorKind.SUPPORT:
            self.support_scope = authz_repo.load_support_scope(s)
            if self.support_scope is None:
                self._deny("No live support grant for this organisation")
        else:
            m = authz_repo.load_membership(s, c.org_id, c.user_id)
            if m is None or m[1] != "ACTIVE":
                self._deny("Not an active member of this organisation")
            self.tier = m[0] if m is not None else None
            self.audience = tier_audience(self.tier)
        return self

    def _deny(self, title: str) -> None:
        self.__exit__(None, None, None)
        raise ShasmiError(ProblemType.AUTHZ_DENIED, title)

    def __exit__(
        self, et: type[BaseException] | None, e: BaseException | None, tb: TracebackType | None
    ) -> None:
        s, self._session = self._session, None
        if s is None:
            return
        try:
            if not self.committed:
                s.rollback()
        finally:
            s.close()

    def commit(self) -> None:
        """Commit the command's transaction. Build the response only after this returns."""
        self.session.commit()
        self.committed = True

    def now(self) -> datetime:
        """Server time from the clock port (audit `at`, leases, deadlines)."""
        return self.clock.now()

    # ---- authorization ------------------------------------------------------------------------------
    def device_registered(self) -> bool:
        """A request's device counts as registered only once an Admin approved it (and it isn't revoked)."""
        if self._device_registered is None:
            c = self.caller
            self._device_registered = (
                c.device_registered
                if c.device_id is None
                else authz_repo.device_approved(self.session, c.org_id, c.user_id, c.device_id)
            )
        return self._device_registered

    def principal(self) -> Principal:
        """Grants, policies and epoch for the caller, loaded once per transaction (cached by epoch)."""
        if self._principal is None:
            s, c = self.session, self.caller
            epoch = authz_repo.load_epoch(s, c.org_id)
            cached = self._cache.get(c.org_id, c.user_id, epoch) if self._cache else None
            if cached is None:
                cached = Principal(
                    org_id=c.org_id,
                    user_id=c.user_id,
                    kind=c.kind,
                    grants=()
                    if c.kind is ActorKind.SUPPORT
                    else authz_repo.load_grants(s, c.org_id, c.user_id, self.now()),
                    context=AccessContext(
                        c.client_ip, c.aal, self.device_registered(), c.offline, self.now(), self.audience
                    ),
                    policies=authz_repo.load_policies(s, c.org_id),
                    support_scope=self.support_scope,  # type: ignore[arg-type]
                    authz_epoch=epoch,
                )
                cached = replace(cached, mfa=self._mfa(cached))
                if self._cache:
                    self._cache.put(cached)
            ctx = AccessContext(
                c.client_ip, c.aal, self.device_registered(), c.offline, self.now(), cached.context.audience,
                factor_verified_at=c.factor_verified_at,
                mfa_trusted=c.mfa_trusted,
            )  # fmt: skip
            now = self.now()
            live = tuple(g for g in cached.grants if g.valid_until is None or g.valid_until > now)
            # request facts are never cached; a cached grant ends at its valid_until by the app clock
            self._principal = replace(cached, context=ctx, grants=live)
        return self._principal

    def _mfa(self, p: Principal) -> MfaRequirement | None:
        """The company MFA rule for a person (support staff follow their own grant rules, not these)."""
        c, s = self.caller, self.session
        if c.kind is not ActorKind.USER:
            return None
        joined, org_required, minutes = authz_repo.load_mfa_member(s, c.org_id, c.user_id)
        subject = subject_from_grants(c.user_id, self.tier, p.grants, joined)
        return resolve(
            authz_repo.load_mfa_rules(s, c.org_id),
            authz_repo.load_mfa_exceptions(s, c.org_id, c.user_id, self.now()),
            subject,
            MfaOrg(c.org_id, org_required, minutes),
        )

    def mfa(self) -> MfaRequirement | None:
        """The caller's resolved MFA rule (None for support and AI actors)."""
        return self.principal().mfa

    def project(self, project_id: UUID) -> Resource:
        """Resolve a project the caller can see, or 404 (RLS hides the rest; existence never leaks)."""
        found = authz_repo.resolve_project(self.session, self.caller.org_id, project_id)
        if found is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        self._time_zones[project_id] = found[1]
        return found[0]

    def package(self, package_id: UUID) -> Resource:
        """Resolve a package through its project, or 404."""
        r = authz_repo.resolve_package(self.session, self.caller.org_id, package_id)
        if r is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        return r

    def bill(self, node_id: UUID) -> Resource:
        """Resolve a BOQ node to its project and BILL, or 404."""
        r = authz_repo.resolve_bill(self.session, self.caller.org_id, node_id)
        if r is None:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
        return r

    def _local(self, r: Resource) -> Principal:
        p = self.principal()
        tz = self._time_zones.get(r.project_id) if r.project_id else None
        local = p.context.local_time.astimezone(ZoneInfo(tz or DEFAULT_TIME_ZONE))
        return replace(p, context=replace(p.context, local_time=local))

    def require(self, key: str, resource: Resource | None = None, *, write: bool = False) -> Decision:
        """Check one permission on a resource (the org itself when None; `write`: inside a command)."""
        r = resource or Resource(self.caller.org_id)
        return require_decision(self._local(r), key, r, write=write)

    # registry-allow-duplicate: same resolution as require(), but returns the decision instead of raising
    def decide(self, key: str, resource: Resource | None = None) -> Decision:
        """require() without raising: the decision and its reason (capabilities, UI hints)."""
        r = resource or Resource(self.caller.org_id)
        return decide(self._local(r), key, r)

    # ---- side records written in the same transaction ---------------------------------------------
    def audit(self, entry: audit.AuditEntry, chain: UUID = audit.CLOUD_CHAIN) -> bytes:
        """Append to the org's audit chain."""
        return audit.append(self.session, self.caller.org_id, entry, self.now(), chain)

    def emit(self, event: Event) -> UUID:
        """Write an outbox row; a relay publishes it after commit (backend checklist T4)."""
        if event.org_id != self.caller.org_id:
            raise ShasmiError(ProblemType.AUTHZ_DENIED, "Event for another organisation")
        oid = new_id()
        payload = canon_json(event.model_dump(mode="json")).decode()
        command_repo.outbox_insert(
            self.session,
            {"id": oid, "org": event.org_id, "topic": event.topic, "payload": payload, "at": self.now()},
        )
        return oid

    def enqueue(
        self,
        kind: str,
        payload: dict[str, object],
        *,
        project_id: UUID | None = None,
        delay: timedelta | None = None,
        max_attempts: int = 3,
    ) -> UUID:
        """Queue a job in this transaction; it runs only if the command commits."""
        jid = new_id()
        now = self.now()
        command_repo.job_insert(
            self.session,
            {"id": jid, "org": self.caller.org_id, "project": project_id, "kind": kind,
             "payload": canon_json(payload).decode(), "by": self.caller.user_id,
             "run_after": now + (delay or timedelta(0)), "max_attempts": max_attempts, "at": now},
        )  # fmt: skip
        return jid


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def transaction[T](
    rt: Runtime,
    caller: Caller,
    fn: Callable[[UnitOfWork], T],
    *,
    commit: bool = False,
    attempts: int = 3,
) -> T:
    """Run `fn` in a unit of work; retry the whole unit on 40001/40P01 (at most `attempts`, with jitter).

    A lock timeout (55P03) becomes 409 conflict/locked. With `commit=True` the unit commits after `fn`
    returns (the command bus and workers use this); otherwise `fn` commits or the unit rolls back.
    """
    for attempt in range(1, attempts + 1):
        try:
            with UnitOfWork(rt, caller) as uow:
                result = fn(uow)
                if commit and not uow.committed:
                    uow.commit()
                return result
        except DBAPIError as exc:
            state = _sqlstate(exc)
            if state == LOCKED_SQLSTATE:
                raise ShasmiError(
                    ProblemType.CONFLICT_LOCKED, "Someone else is changing this; try again"
                ) from exc
            if state not in RETRY_SQLSTATES or attempt == attempts:
                raise
            _sleep(random.uniform(0.01, 0.05) * 2**attempt)  # noqa: S311 - jitter, not crypto
    raise AssertionError("unreachable")  # pragma: no cover
