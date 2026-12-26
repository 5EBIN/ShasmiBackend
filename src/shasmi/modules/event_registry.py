"""Every module's outbox event handlers by topic, for the relay process (`shasmi relay`).

A handler gets each event at least once, in the order events were written, and must be idempotent
(dedupe on `OutboxEvent.id`). Topics with no handler here stay queued in the outbox untouched. Email
notices (Sprint 3 T7) are the first handlers; MFA's reset event waits for its own handler.
"""

from __future__ import annotations

from typing import Any

from shasmi.modules.notifications.mail import mail_handlers
from shasmi.platform.jobs import EventHandler
from shasmi.platform.uow import Runtime

__all__ = ["event_handlers"]


def event_handlers(adapters: Any, rt: Runtime, app_url: str | None = None) -> dict[str, EventHandler]:
    """One handler per topic, wired to the profile's adapters and the worker's database runtime."""
    handlers: dict[str, EventHandler] = {}
    handlers.update(mail_handlers(rt, adapters.notify, app_url))
    return handlers
