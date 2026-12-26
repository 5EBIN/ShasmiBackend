"""Wire models for company settings that are Sebin's calls (Sprint 3 T0): contract defaults and which
events send email. Nothing is preset: every value is null and no event sends email until the company
chooses."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from shasmi.api.types import StrictModel
from shasmi.modules.post_contract.schemas import ContractRules

__all__ = ["PLANNED_COMMANDS", "ContractDefaults", "NotificationSetting", "NotificationSettings"]

PLANNED_COMMANDS: tuple[str, ...] = ("org.notifications.set",)  # track T7 (contract defaults: post_contract)


class ContractDefaults(StrictModel):
    """The company's defaults for new contracts (copied into a contract when it is frozen)."""

    rules: ContractRules
    version: int


class NotificationSetting(StrictModel):
    """Whether one event sends email."""

    event_key: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{2,60}$")]
    mail_enabled: bool


class NotificationSettings(StrictModel):
    """The company's email list: every event it has chosen on or off. Unlisted events send no email."""

    events: Annotated[list[NotificationSetting], Field(max_length=200)]
