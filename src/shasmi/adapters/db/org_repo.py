"""SQL for the org-less sign-in lookup: the caller's own active memberships (shasmi_priv.my_orgs, 0010)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows

__all__ = ["my_orgs"]

_MINE = text("SELECT org_id, name, slug, tier, org_role FROM shasmi_priv.my_orgs()")


def my_orgs(s: Session) -> list[dict[str, Any]]:
    """Orgs where the bound user (app.user_id) is an ACTIVE member, by name. No other user's rows."""
    return all_rows(s, _MINE, {})
