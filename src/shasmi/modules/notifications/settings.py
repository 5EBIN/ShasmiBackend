"""The company's email list (org.notifications.set): one switch per event in `MAIL_EVENTS`.

The list is one document: its version is the ETag ("1" before the company changes anything). A PUT names
the switches it sets; events it leaves out go back to their default. Unknown events are refused, so a
typo can't look saved.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from shasmi.adapters.db import notification_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules._settings import NotificationSettings
from shasmi.modules.boq.layout import VERSION_KEY
from shasmi.modules.notifications.events import MAIL_EVENTS
from shasmi.platform.authz.decide import Decision
from shasmi.platform.bus import CommandBus, CommandResult, expect_version
from shasmi.platform.envelope import Command
from shasmi.platform.uow import UnitOfWork

__all__ = ["mail_enabled", "notifications_body", "register"]


def _state(uow: UnitOfWork) -> tuple[dict[str, bool], int]:
    rows = notification_repo.mail_settings(uow.session, uow.caller.org_id)
    chosen = {r["event_key"]: bool(r["mail_enabled"]) for r in rows}
    on = {key: chosen.get(key, ev.default_on) for key, ev in MAIL_EVENTS.items()}
    return on, max((int(r["version"]) for r in rows), default=1)


def notifications_body(uow: UnitOfWork) -> tuple[dict[str, Any], int]:
    """The email list as the API returns it (every known event), and its version."""
    on, version = _state(uow)
    return {"events": [{"event_key": k, "mail_enabled": v} for k, v in on.items()]}, version


def mail_enabled(uow: UnitOfWork, event_key: str) -> bool:
    """Whether `event_key` sends email for the caller's company."""
    return _state(uow)[0].get(event_key, False)


def _set(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    p = _kit.parse(NotificationSettings, cmd)
    _, version = _state(uow)
    expect_version(version, cmd.expected_version)
    keys = [e.event_key for e in p.events]
    unknown = sorted(set(keys) - MAIL_EVENTS.keys())
    if unknown:
        raise ShasmiError(ProblemType.VALIDATION, "These events don't send email", ", ".join(unknown))
    if len(keys) != len(set(keys)):
        raise ShasmiError(ProblemType.VALIDATION, "An event is listed twice")
    given = {e.event_key: e.mail_enabled for e in p.events}
    values = {k: given.get(k, ev.default_on) for k, ev in MAIL_EVENTS.items()}
    org: UUID = uow.caller.org_id
    who = {"by": uow.caller.user_id, "at": uow.now(), "version": version + 1}
    notification_repo.mail_settings_replace(uow.session, org, values, who)
    body, new = notifications_body(uow)
    return CommandResult(body | {VERSION_KEY: new}, 200, "notification_settings", org, {"events": values})


def register(bus: CommandBus) -> None:
    """The email list command (CRITICAL, like the company's other rules)."""
    bus.register("org.notifications.set", 1, permission="org.policies.manage", handler=_set)
