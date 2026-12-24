"""SQL for sync: devices, checkout leases, receipts, quarantine (ADR 0004), in the caller's unit of work."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import TextClause, text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.core.canon import canon_json

__all__ = [
    "checkout_get",
    "checkout_insert",
    "checkout_release",
    "checkout_release_expired",
    "checkout_renew",
    "device_ack",
    "device_chain",
    "device_get",
    "project_base",
    "quarantine_list",
    "quarantine_put",
    "receipt_get",
    "receipt_put",
]

_DEVICE = text("""
SELECT id, user_id, public_key, grace_until, last_acked_seq, last_package_sha256, revoked_at
  FROM shasmi.devices WHERE org_id = :org AND id = :id FOR UPDATE
""")
_ACK = text("""
UPDATE shasmi.devices SET last_acked_seq = GREATEST(last_acked_seq, :seq) WHERE org_id = :org AND id = :id
""")
_CHAIN = text("UPDATE shasmi.devices SET last_package_sha256 = :sha WHERE org_id = :org AND id = :id")
_BASE = text("""
SELECT p.version, coalesce((SELECT max(c.rev) FROM shasmi.change_events c
                            WHERE c.org_id = :org AND c.project_id = p.id), 0) AS rev
  FROM shasmi.projects p WHERE p.org_id = :org AND p.id = :project AND p.deleted_at IS NULL
""")
_CO_GET = text("""
SELECT id, project_id, device_id, scope_node_id, base_rev, base_versions, lease_expires_at, released_at
  FROM shasmi.checkouts WHERE org_id = :org AND id = :id
""")
_CO_EXPIRE = text("""
UPDATE shasmi.checkouts SET released_at = :now
 WHERE org_id = :org AND project_id = :project AND released_at IS NULL AND lease_expires_at <= :now
   AND coalesce(scope_node_id, '00000000-0000-0000-0000-000000000000')
     = coalesce(CAST(:scope AS uuid), '00000000-0000-0000-0000-000000000000')
""")
_CO_INSERT = text("""
INSERT INTO shasmi.checkouts (id, org_id, project_id, device_id, scope_node_id, base_rev, base_versions,
                              lease_expires_at)
VALUES (:id, :org, :project, :device, :scope, :base_rev, CAST(:base_versions AS jsonb), :expires)
ON CONFLICT DO NOTHING
""")
_CO_RENEW = text("""
UPDATE shasmi.checkouts SET lease_expires_at = :expires
 WHERE org_id = :org AND id = :id AND device_id = :device AND released_at IS NULL AND lease_expires_at > :now
""")
_CO_RELEASE = text("""
UPDATE shasmi.checkouts SET released_at = :now
 WHERE org_id = :org AND id = :id AND device_id = :device AND released_at IS NULL
""")
_RECEIPT = text("""
SELECT client_command_id, local_seq, outcome, cloud_rev, result, received_at
  FROM shasmi.sync_receipts WHERE org_id = :org AND device_id = :device AND client_command_id = :ccid
""")
_RECEIPT_PUT = text("""
INSERT INTO shasmi.sync_receipts (org_id, device_id, client_command_id, local_seq, outcome, cloud_rev, result,
                                  received_at)
VALUES (:org, :device, :ccid, :seq, :outcome, :rev, CAST(:result AS jsonb), :at)
ON CONFLICT (org_id, device_id, client_command_id) DO NOTHING
""")
_QUARANTINE = text("""
INSERT INTO shasmi.sync_quarantine (id, org_id, device_id, client_command_id, command, reason, received_at)
VALUES (:id, :org, :device, :ccid, CAST(:command AS jsonb), :reason, :at)
""")
_QUARANTINE_LIST = text("""
SELECT id, client_command_id, command, reason, received_at FROM shasmi.sync_quarantine
 WHERE org_id = :org AND device_id = :device AND resolved_at IS NULL ORDER BY received_at, id
""")


def _one(result: object) -> bool:
    return getattr(result, "rowcount", 0) == 1


def _write_json(s: Session, stmt: TextClause, row: dict[str, Any], key: str) -> bool:
    return _one(s.execute(stmt, row | {key: canon_json(row[key]).decode()}))


def device_get(s: Session, org: UUID, device: UUID) -> dict[str, Any] | None:
    """The device row, locked for this upload (one upload per device at a time)."""
    return first_row(s, _DEVICE, {"org": org, "id": device})


def device_ack(s: Session, org: UUID, device: UUID, seq: int) -> None:
    """Move the device's acknowledged seq forward (never back)."""
    s.execute(_ACK, {"org": org, "id": device, "seq": seq})


def device_chain(s: Session, org: UUID, device: UUID, sha: str) -> None:
    """Record the last fully processed package; the next one must name it (B3)."""
    s.execute(_CHAIN, {"org": org, "id": device, "sha": sha})


def project_base(s: Session, org: UUID, project: UUID) -> dict[str, Any] | None:
    """Current project version and change-log rev, or None for a missing project."""
    return first_row(s, _BASE, {"org": org, "project": project})


def checkout_get(s: Session, org: UUID, checkout: UUID) -> dict[str, Any] | None:
    """One checkout lease."""
    return first_row(s, _CO_GET, {"org": org, "id": checkout})


def checkout_release_expired(s: Session, org: UUID, project: UUID, scope: UUID | None, now: datetime) -> None:
    """Release a lapsed lease on this scope so a new one can be taken."""
    s.execute(_CO_EXPIRE, {"org": org, "project": project, "scope": scope, "now": now})


def checkout_insert(s: Session, row: dict[str, Any]) -> bool:
    """Take the lease; False when another live lease holds the scope (one_live_lease index)."""
    return _write_json(s, _CO_INSERT, row, "base_versions")


def checkout_renew(s: Session, row: dict[str, Any]) -> bool:
    """Extend a live lease held by this device (row: org, id, device, now, expires)."""
    return _one(s.execute(_CO_RENEW, row))


def checkout_release(s: Session, org: UUID, checkout: UUID, device: UUID, now: datetime) -> bool:
    """Give the lease back."""
    p = {"org": org, "id": checkout, "device": device, "now": now}
    return _one(s.execute(_CO_RELEASE, p))


def receipt_get(s: Session, org: UUID, device: UUID, ccid: UUID) -> dict[str, Any] | None:
    """The stored receipt for an uploaded command, if any."""
    return first_row(s, _RECEIPT, {"org": org, "device": device, "ccid": ccid})


def receipt_put(s: Session, row: dict[str, Any]) -> bool:
    """Record a receipt; False if one already exists (a concurrent upload got there first)."""
    return _write_json(s, _RECEIPT_PUT, row, "result")


def quarantine_put(s: Session, row: dict[str, Any]) -> None:
    """Park a command the cloud could not apply, for the user to resolve."""
    _write_json(s, _QUARANTINE, row, "command")


def quarantine_list(s: Session, org: UUID, device: UUID) -> list[dict[str, Any]]:
    """Open quarantine entries for a device (the desktop's Unsynced changes panel)."""
    return all_rows(s, _QUARANTINE_LIST, {"org": org, "device": device})
