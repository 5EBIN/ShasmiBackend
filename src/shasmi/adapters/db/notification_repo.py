"""SQL for email notices (Sprint 3 T7): the company's email list (notification_settings, migration 0022),
and the company's active members (who could act on a request)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows

__all__ = ["active_members", "mail_settings", "mail_settings_replace"]

_SETTINGS = text("""
SELECT event_key, mail_enabled, version FROM shasmi.notification_settings
 WHERE org_id = :org AND deleted_at IS NULL
""")
_UPSERT = text("""
INSERT INTO shasmi.notification_settings (org_id, event_key, mail_enabled, updated_by, updated_at, version)
VALUES (:org, :key, :on, :by, :at, :version)
ON CONFLICT (org_id, event_key) DO UPDATE
   SET mail_enabled = EXCLUDED.mail_enabled, updated_by = EXCLUDED.updated_by,
       updated_at = EXCLUDED.updated_at, version = EXCLUDED.version, deleted_at = NULL
""")
_MEMBERS = text("""
SELECT user_id FROM shasmi.org_memberships WHERE org_id = :org AND status = 'ACTIVE' ORDER BY user_id
""")


def mail_settings(s: Session, org: UUID) -> list[dict[str, Any]]:
    """The company's chosen email switches (event_key, mail_enabled, version)."""
    return all_rows(s, _SETTINGS, {"org": org})


def mail_settings_replace(s: Session, org: UUID, values: Mapping[str, bool], who: Mapping[str, Any]) -> None:
    """Write one row per event; `who` holds by, at and the document's new version."""
    for key, on in sorted(values.items()):
        s.execute(_UPSERT, {"org": org, "key": key, "on": on} | dict(who))


def active_members(s: Session, org: UUID) -> list[UUID]:
    """Every ACTIVE member of the company."""
    return [r.user_id for r in s.execute(_MEMBERS, {"org": org}).all()]
