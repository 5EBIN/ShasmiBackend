"""Command and event envelopes shared by the API, the desktop outbox and sync.

Every write is a Command. The cloud re-runs uploaded commands (ADR 0004), so the envelope carries
what replay needs: who, which org and project, the version it was based on, and a client id.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import Field

from shasmi.api.types import StrictModel

__all__ = ["Actor", "ActorKind", "Command", "Event"]


class ActorKind(StrEnum):
    """Who acts; matches audit_events.actor_kind."""

    USER = "USER"
    WORKER = "WORKER"
    AI = "AI"
    SUPPORT = "SUPPORT"
    SYSTEM = "SYSTEM"


class Actor(StrictModel):
    """The verified caller. Never built from client input; grants are loaded per request."""

    kind: ActorKind
    user_id: UUID | None
    org_id: UUID
    session_id: UUID | None = None
    device_id: UUID | None = None


class Command(StrictModel):
    """One write. `type` and `version` select the handler; old versions keep an upgrader."""

    type: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$", max_length=80)
    version: int = Field(ge=1)
    client_command_id: UUID
    org_id: UUID
    project_id: UUID | None = None
    expected_version: int | None = Field(default=None, ge=1)  # optimistic lock on the target root
    base_rev: int | None = Field(default=None, ge=0)  # project rev the device worked from (sync)
    origin_device_id: UUID | None = None
    local_seq: int | None = Field(default=None, ge=1)
    issued_at: datetime  # device time; the server's received_at decides deadlines
    payload: dict[str, Any]


class Event(StrictModel):
    """Something that happened, written to the outbox in the command's transaction."""

    topic: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$", max_length=80)
    org_id: UUID
    project_id: UUID | None = None
    caused_by: UUID  # client_command_id
    payload: dict[str, Any]
