"""SQL for projects, their exchange rates and the per-project change log (change_events)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.adapters.db._unique import insert_unique

__all__ = [
    "INSERT",
    "PROJECT_COLUMNS",
    "change_insert",
    "change_next_rev",
    "fx_get",
    "fx_insert",
    "fx_list",
    "fx_tombstone",
    "fx_update",
    "master_markups",
    "project_archive",
    "project_get",
    "project_insert",
    "project_list",
    "project_lock",
    "project_set_locked",
    "project_update",
]

PROJECT_COLUMNS = (
    "id", "code", "name", "kind", "stage", "client_name", "region", "project_type", "measurement_std",
    "currency", "base_date", "time_zone", "rounding_rate_dp", "rounding_amount_dp", "round_rate_before_amt",
    "rounding_mode", "version", "archived_at", "locked_at", "net_total", "gross_total", "created_at",
)  # fmt: skip
EDITABLE = frozenset(
    {"code", "name", "client_name", "region", "project_type", "measurement_std", "currency", "base_date",
     "time_zone", "rounding_rate_dp", "rounding_amount_dp", "round_rate_before_amt", "rounding_mode"}
)  # fmt: skip
_GET = text("""
SELECT id, code, name, kind, stage, client_name, region, project_type, measurement_std, currency,
       base_date, time_zone,
       rounding_rate_dp, rounding_amount_dp, round_rate_before_amt, rounding_mode, version,
       archived_at, locked_at,
       net_total, gross_total, created_at
  FROM shasmi.projects WHERE id = :id AND org_id = :org AND deleted_at IS NULL
""")
_LOCK = text("""
SELECT id, code, name, kind, stage, client_name, region, project_type, measurement_std, currency,
       base_date, time_zone,
       rounding_rate_dp, rounding_amount_dp, round_rate_before_amt, rounding_mode, version,
       archived_at, locked_at,
       net_total, gross_total, created_at
  FROM shasmi.projects WHERE id = :id AND org_id = :org AND deleted_at IS NULL FOR UPDATE
""")
_LIST = text("""
SELECT id, code, name, kind, stage, client_name, region, project_type, measurement_std, currency,
       base_date, time_zone,
       rounding_rate_dp, rounding_amount_dp, round_rate_before_amt, rounding_mode, version,
       archived_at, locked_at,
       net_total, gross_total, created_at
  FROM shasmi.projects
 WHERE org_id = :org AND deleted_at IS NULL AND (:archived OR archived_at IS NULL)
 ORDER BY created_at DESC, id DESC LIMIT :limit OFFSET :offset
""")
INSERT = text("""
INSERT INTO shasmi.projects (id, org_id, code, name, kind, client_name, region, project_type, measurement_std,
       currency, base_date, time_zone, rounding_rate_dp, rounding_amount_dp, round_rate_before_amt,
       rounding_mode,
       created_by, created_at)
VALUES (:id, :org, :code, :name, :kind, :client_name, :region, :project_type, :measurement_std, :currency,
        :base_date, :time_zone, :rounding_rate_dp, :rounding_amount_dp, :round_rate_before_amt,
        :rounding_mode,
        :by, :at)
""")
_UPDATE = text("""
UPDATE shasmi.projects SET code = :code, name = :name, client_name = :client_name, region = :region,
       project_type = :project_type, measurement_std = :measurement_std, currency = :currency,
       base_date = :base_date, time_zone = :time_zone, rounding_rate_dp = :rounding_rate_dp,
       rounding_amount_dp = :rounding_amount_dp, round_rate_before_amt = :round_rate_before_amt,
       rounding_mode = :rounding_mode, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_ARCHIVE = text(
    "UPDATE shasmi.projects SET archived_at = :at, version = version + 1 WHERE id = :id AND org_id = :org"
)
_SET_LOCKED = text(
    "UPDATE shasmi.projects SET locked_at = :at, version = version + 1 WHERE id = :id AND org_id = :org"
)
_MASTER_MARKUPS = text("""
SELECT m.label, m.kind, m.value, m.category, m.sort_order, m.compound FROM shasmi.markup_rules m
  JOIN shasmi.projects p ON p.id = m.project_id AND p.org_id = m.org_id
 WHERE m.org_id = :org AND p.kind = 'MASTER' AND p.deleted_at IS NULL AND p.archived_at IS NULL
   AND m.deleted_at IS NULL AND m.scope_node_id IS NULL
   AND p.id = (SELECT q.id FROM shasmi.projects q WHERE q.org_id = :org AND q.kind = 'MASTER'
                 AND q.deleted_at IS NULL AND q.archived_at IS NULL ORDER BY q.created_at, q.id LIMIT 1)
 ORDER BY m.sort_order, m.label
""")
_NEXT_REV = text(
    "SELECT coalesce(max(rev), 0) + 1 FROM shasmi.change_events WHERE project_id = :p AND org_id = :org"
)
_CHANGE = text("""
INSERT INTO shasmi.change_events (org_id, project_id, rev, user_id, at, command, inverse, summary, node_ids,
       resource_ids, origin_device_id, client_command_id, local_seq, base_rev, received_at)
VALUES (:org, :project, :rev, :user, :at, CAST(:command AS jsonb), CAST(:inverse AS jsonb), :summary, :nodes,
        :resources, :device, :ccid, :seq, :base_rev, :at)
""")
_FX_LIST = text("""
SELECT id, currency, rate, rate_date, source, version FROM shasmi.project_fx_rates
 WHERE org_id = :org AND project_id = :p AND deleted_at IS NULL ORDER BY currency
""")
_FX_GET = text("""
SELECT id, currency, rate, rate_date, source, version FROM shasmi.project_fx_rates
 WHERE org_id = :org AND project_id = :p AND id = :id AND deleted_at IS NULL FOR UPDATE
""")
_FX_BY_CURRENCY = text("""
SELECT id,
       deleted_at FROM shasmi.project_fx_rates
 WHERE org_id = :org AND project_id = :p AND currency = :currency
   FOR UPDATE
""")
_FX_REVIVE = text("""
UPDATE shasmi.project_fx_rates SET rate = :rate, rate_date = :rate_date, source = :source, deleted_at = NULL,
       version = version + 1 WHERE id = :id AND org_id = :org
""")
_FX_INSERT = text("""
INSERT INTO shasmi.project_fx_rates (id, org_id, project_id, currency, rate, rate_date, source)
VALUES (:id, :org, :p, :currency, :rate, :rate_date, :source)
""")
_FX_UPDATE = text("""
UPDATE shasmi.project_fx_rates SET rate = :rate, rate_date = :rate_date, source = :source,
       version = version + 1
 WHERE id = :id AND org_id = :org
""")
_FX_TOMB = text("""
UPDATE shasmi.project_fx_rates SET deleted_at = :at, version = version + 1
 WHERE id = :id AND org_id = :org
""")


def project_get(s: Session, org: UUID, project: UUID) -> dict[str, Any] | None:
    """A visible, live project row."""
    return first_row(s, _GET, {"id": project, "org": org})


def project_lock(s: Session, org: UUID, project: UUID) -> dict[str, Any] | None:
    """The project row, locked FOR UPDATE: commands on one project run one at a time."""
    return first_row(s, _LOCK, {"id": project, "org": org})


def project_list(s: Session, org: UUID, *, limit: int, offset: int, archived: bool) -> list[dict[str, Any]]:
    """Visible projects, newest first (RLS hides the rest)."""
    return all_rows(s, _LIST, {"org": org, "limit": limit, "offset": offset, "archived": archived})


def project_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Insert a project."""
    s.execute(INSERT, row)


def project_update(s: Session, org: UUID, project: UUID, values: Mapping[str, Any]) -> bool:
    """Write the editable columns (callers merge their patch into the row); False if the code is taken."""
    return insert_unique(s, _UPDATE, {k: values[k] for k in EDITABLE} | {"id": project, "org": org})


def project_archive(s: Session, org: UUID, project: UUID, at: datetime) -> None:
    """Archive (projects are never deleted)."""
    s.execute(_ARCHIVE, {"id": project, "org": org, "at": at})


def project_set_locked(s: Session, org: UUID, project: UUID, at: datetime | None) -> None:
    """Set or clear the tender lock."""
    s.execute(_SET_LOCKED, {"id": project, "org": org, "at": at})


def master_markups(s: Session, org: UUID) -> list[dict[str, Any]]:
    """Project-wide markup rules of the org's MASTER project (the company template), if visible."""
    return all_rows(s, _MASTER_MARKUPS, {"org": org})


def change_next_rev(s: Session, org: UUID, project: UUID) -> int:
    """Next change_events.rev for a project (call with the project row locked)."""
    return int(s.execute(_NEXT_REV, {"p": project, "org": org}).scalar_one())


def change_insert(
    s: Session, row: Mapping[str, Any], nodes: Sequence[UUID], resources: Sequence[UUID]
) -> None:
    """Append one change event."""
    params = dict(row) | {
        "command": json.dumps(row["command"], sort_keys=True),
        "inverse": json.dumps(row["inverse"], sort_keys=True, default=str),
        "nodes": list(nodes),
        "resources": list(resources),
    }
    s.execute(_CHANGE, params)


def fx_list(s: Session, org: UUID, project: UUID) -> list[dict[str, Any]]:
    """Live exchange rates of a project."""
    return all_rows(s, _FX_LIST, {"org": org, "p": project})


def fx_get(s: Session, org: UUID, project: UUID, fx: UUID) -> dict[str, Any] | None:
    """One live exchange rate, locked."""
    return first_row(s, _FX_GET, {"org": org, "p": project, "id": fx})


def fx_insert(s: Session, row: Mapping[str, Any]) -> UUID | None:
    """Add a rate (reviving a removed row for the same currency); None when the currency already has one."""
    found = s.execute(
        _FX_BY_CURRENCY, {"org": row["org"], "p": row["p"], "currency": row["currency"]}
    ).first()
    if found is None:
        s.execute(_FX_INSERT, row)
        return UUID(str(row["id"]))
    if found.deleted_at is None:
        return None
    s.execute(_FX_REVIVE, dict(row) | {"id": found.id})
    return UUID(str(found.id))


# registry-allow-duplicate: same shape as other single-row writes, different statement
def fx_update(s: Session, org: UUID, fx: UUID, values: Mapping[str, Any]) -> None:
    """Change a rate."""
    s.execute(_FX_UPDATE, dict(values) | {"id": fx, "org": org})


def fx_tombstone(s: Session, org: UUID, fx: UUID, at: datetime) -> None:
    """Remove a rate (tombstone; adding the currency again revives the row)."""
    s.execute(_FX_TOMB, {"id": fx, "org": org, "at": at})
