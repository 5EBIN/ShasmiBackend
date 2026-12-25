"""Shasmi's support desk: which staff account takes a break-glass grant (SupportDeskPort).

One on-duty account for now, named by its user id in SHASMI_SUPPORT_USER_ID (the staff member signs in
once so the account exists). A rota or ticketing tool can replace this behind the same port later.
"""

from __future__ import annotations

import os
from uuid import UUID

__all__ = ["EnvSupportDesk"]


class EnvSupportDesk:
    """The on-duty support account from the environment, or None when it isn't set (grants are refused)."""

    def __init__(self, var: str = "SHASMI_SUPPORT_USER_ID") -> None:
        self._var = var

    def on_duty_user(self, org_id: UUID) -> UUID | None:
        """The configured account (read on each grant, so a hand-over needs no restart)."""
        raw = os.environ.get(self._var, "").strip()
        try:
            return UUID(raw) if raw else None
        except ValueError:
            return None
