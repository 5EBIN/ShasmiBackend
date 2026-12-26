"""Relay handlers that turn notice events into email (one per recipient, through NotifyPort).

Each handler reads the company's switch and works out the recipients in one worker transaction bound to
the person who acted (RLS applies as for them), then sends. The relay gives an event at least once; every
email carries a Message-ID made from the event and the recipient (RFC 5322 3.6.4), so a resend after a
crash is the same message, not a new one. Nobody gets email about their own act.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from shasmi.adapters.db import approval_repo, notification_repo, project_repo, user_repo
from shasmi.adapters.db.authz_repo import load_grants
from shasmi.modules.notifications.events import (
    APPROVAL_DECIDED,
    APPROVAL_REQUESTED,
    IPC_CERTIFIED,
    ApprovalDecided,
    ApprovalRequested,
    IpcCertified,
)
from shasmi.modules.notifications.settings import mail_enabled
from shasmi.platform.authz.grants import Resource, effective_keys
from shasmi.platform.envelope import ActorKind
from shasmi.platform.jobs import EventHandler, OutboxEvent
from shasmi.platform.uow import Caller, Runtime, UnitOfWork, transaction
from shasmi.ports.protocols import NotifyPort

__all__ = ["CONTRACT_TEAM_KEYS", "MAX_RECIPIENTS", "holders", "mail_handlers"]

log = logging.getLogger("shasmi.mail")
MAX_RECIPIENTS = 25  # an approval or IPC notice to more people than this goes to the first 25 (logged)
CONTRACT_TEAM_KEYS = ("ipc.prepare", "finance.read")  # who prepares IPCs, and finance who pays them
_KIND = {"ESTIMATE_LOCK": "the estimate lock", "LIBRARY_RATE": "a library rate", "AWARD": "an award"}

Send = tuple[UUID, dict[str, str]]
Plan = Callable[[UnitOfWork, Mapping[str, Any]], list[Send]]


def holders(uow: UnitOfWork, keys: tuple[str, ...], resource: Resource) -> list[UUID]:
    """Active members whose grants give any of `keys` on `resource` (who could act, before context rules
    such as working hours or MFA, which apply when they open it)."""
    s, org = uow.session, uow.caller.org_id
    return [
        m for m in notification_repo.active_members(s, org)
        if effective_keys(load_grants(s, org, m, uow.now()), resource) & set(keys)
    ]  # fmt: skip


def _resource(uow: UnitOfWork, project: UUID | None) -> Resource:
    return uow.project(project) if project else Resource(uow.caller.org_id)


def _project_name(uow: UnitOfWork, project: UUID | None) -> str:
    row = project_repo.project_get(uow.session, uow.caller.org_id, project) if project else None
    return str(row["name"]) if row else "the company library"


def _who(uow: UnitOfWork) -> str:
    assert uow.caller.user_id is not None
    return user_repo.display_name(uow.session, uow.caller.user_id) or "Someone"


def _link(app_url: str | None, project: UUID | None) -> str:
    if not app_url:
        return "Open Shasmi to see it."
    return f"Open it in Shasmi: {app_url.rstrip('/')}/#/projects/{project}" if project else (
        f"Open it in Shasmi: {app_url.rstrip('/')}/#/library"
    )  # fmt: skip


def _cap(people: list[UUID], topic: str) -> list[UUID]:
    if len(people) > MAX_RECIPIENTS:
        log.warning("%s: %d recipients, sending to the first %d", topic, len(people), MAX_RECIPIENTS)
    return people[:MAX_RECIPIENTS]


def _requested(app_url: str | None) -> Plan:
    def plan(uow: UnitOfWork, raw: Mapping[str, Any]) -> list[Send]:
        e = ApprovalRequested.model_validate(raw)
        skip = {e.requested_by}
        if e.kind != "AWARD":  # four eyes: who changed it can't approve it (they can self-approve in-app)
            skip |= set(approval_repo.contributors(uow.session, uow.caller.org_id, e.request_id))
        people = [p for p in holders(uow, (e.permission,), _resource(uow, e.project_id)) if p not in skip]
        data = {"who": _who(uow), "what": f"{_KIND[e.kind]} for {e.subject}",
                "project": _project_name(uow, e.project_id),
                "link": _link(app_url, e.project_id)}  # fmt: skip
        return [(p, data) for p in _cap(people, APPROVAL_REQUESTED)]

    return plan


def _decided(app_url: str | None) -> Plan:
    def plan(uow: UnitOfWork, raw: Mapping[str, Any]) -> list[Send]:
        e = ApprovalDecided.model_validate(raw)
        if e.requested_by == e.decided_by:
            return []
        data = {"who": _who(uow), "what": f"{_KIND[e.kind]} for {e.subject}", "state": e.state.lower(),
                "project": _project_name(uow, e.project_id), "link": _link(app_url, e.project_id),
                "reason": f"Reason: {e.reason}" if e.reason else ""}  # fmt: skip
        return [(e.requested_by, data)]

    return plan


def _certified(app_url: str | None) -> Plan:
    def plan(uow: UnitOfWork, raw: Mapping[str, Any]) -> list[Send]:
        e = IpcCertified.model_validate(raw)
        team = holders(uow, CONTRACT_TEAM_KEYS, uow.project(e.project_id))
        team = [p for p in team if p != e.certified_by]
        data = {"who": _who(uow), "number": str(e.number), "project": _project_name(uow, e.project_id),
                "amount": f"{e.currency} {e.net_certified}",
                "link": _link(app_url, e.project_id)}  # fmt: skip
        return [(p, data) for p in _cap(team, IPC_CERTIFIED)]

    return plan


_ACTOR = {APPROVAL_REQUESTED: "requested_by", APPROVAL_DECIDED: "decided_by", IPC_CERTIFIED: "certified_by"}
_PLANS: dict[str, Callable[[str | None], Plan]] = {
    APPROVAL_REQUESTED: _requested, APPROVAL_DECIDED: _decided, IPC_CERTIFIED: _certified,
}  # fmt: skip


def _handler(rt: Runtime, notify: NotifyPort, topic: str, plan: Plan) -> EventHandler:
    def handle(event: OutboxEvent) -> None:
        raw = event.payload.get("payload", event.payload)  # the outbox stores the whole Event
        actor = UUID(str(raw[_ACTOR[topic]]))
        caller = Caller(event.org_id, actor, kind=ActorKind.WORKER)

        def work(uow: UnitOfWork) -> list[Send]:
            return plan(uow, raw) if mail_enabled(uow, topic) else []

        for to, data in transaction(rt, caller, work):
            notify.send(event.org_id, to, topic, data, dedupe=f"{event.id}.{to}")

    return handle


def mail_handlers(rt: Runtime, notify: NotifyPort, app_url: str | None = None) -> dict[str, EventHandler]:
    """One relay handler per notice topic."""
    return {t: _handler(rt, notify, t, make(app_url)) for t, make in _PLANS.items()}
