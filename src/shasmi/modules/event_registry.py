"""Every module's outbox event handlers by topic, for the relay process (`shasmi relay`).

A handler gets each event at least once, in the order events were written, and must be idempotent
(dedupe on `OutboxEvent.id`). Topics with no handler here stay queued in the outbox untouched. None yet:
which events send email is still to be decided, and MFA's reset event waits for its own handler.
"""

from __future__ import annotations

from typing import Any

from shasmi.platform.jobs import EventHandler

__all__ = ["event_handlers"]


def event_handlers(adapters: Any) -> dict[str, EventHandler]:
    """One handler per topic, wired to the profile's adapters."""
    handlers: dict[str, EventHandler] = {}
    return handlers
