"""SQL for bid leveling (Sprint 3 T2): packages, alternates, package items, quotes and their lines and
qualifications, soft and final awards, commitments, the vendor directory, and the rate push into the BOQ.

Every statement filters on org_id (RLS is the floor underneath) and on the project where the table has one;
child tables without a project column are reached through their package or quote.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.adapters.db._unique import insert_unique

__all__ = [
    "alternate_insert",
    "alternates_of",
    "award_insert",
    "awarded_keys",
    "boq_items_live",
    "boq_push",
    "commitment_get",
    "commitment_insert",
    "commitment_list",
    "items_insert",
    "items_live",
    "items_tombstone",
    "level_rows",
    "line_get",
    "line_tombstone",
    "line_update",
    "lines_insert",
    "lines_of",
    "package_get",
    "package_insert",
    "package_list",
    "package_set_status",
    "package_update",
    "quals_of",
    "quals_replace",
    "quote_get",
    "quote_insert",
    "quote_list",
    "quote_revision_next",
    "quote_update",
    "resource_push",
    "resources_live",
    "soft_award_live",
    "soft_award_retire",
    "vendor_get",
    "vendor_insert",
    "vendor_list",
    "vendor_update",
]

_UUIDS = ARRAY(PG_UUID(as_uuid=True))

# --- packages -----------------------------------------------------------------------------------
_PKG_GET = text(
    """
SELECT p.id, p.name, p.category, p.status, p.currency, p.due_date, p.version,
       (SELECT count(*) FROM shasmi.package_items i
         WHERE i.org_id = p.org_id AND i.package_id = p.id AND i.deleted_at IS NULL) AS item_count,
       (SELECT count(*) FROM shasmi.quotes q
         WHERE q.org_id = p.org_id AND q.package_id = p.id AND q.deleted_at IS NULL) AS quote_count
  FROM shasmi.packages p
 WHERE p.org_id = :org AND p.project_id = :project AND p.id = :id AND p.deleted_at IS NULL
"""
)
_PKG_LOCK = text(
    "SELECT id FROM shasmi.packages WHERE org_id = :org AND project_id = :project AND id = :id"
    " AND deleted_at IS NULL FOR UPDATE"
)
_PKG_LIST = text(
    """
SELECT p.id, p.name, p.category, p.status, p.currency, p.due_date, p.version,
       (SELECT count(*) FROM shasmi.package_items i
         WHERE i.org_id = p.org_id AND i.package_id = p.id AND i.deleted_at IS NULL) AS item_count,
       (SELECT count(*) FROM shasmi.quotes q
         WHERE q.org_id = p.org_id AND q.package_id = p.id AND q.deleted_at IS NULL) AS quote_count
  FROM shasmi.packages p
 WHERE p.org_id = :org AND p.project_id = :project AND p.deleted_at IS NULL
   AND (CAST(:category AS text) IS NULL OR p.category = :category)
 ORDER BY p.name, p.id LIMIT :limit OFFSET :offset
"""
)
_PKG_INSERT = text("""
INSERT INTO shasmi.packages (id, org_id, project_id, name, category, due_date, currency)
VALUES (:id, :org, :project, :name, :category, :due_date, :currency)
""")
_PKG_UPDATE = text("""
UPDATE shasmi.packages SET name = :name, currency = :currency, due_date = :due_date, status = :status,
       version = version + 1
 WHERE org_id = :org AND id = :id
""")
_PKG_STATUS = text(
    "UPDATE shasmi.packages SET status = :status, version = version + 1 WHERE org_id = :org AND id = :id"
)
_ALT_INSERT = text("""
INSERT INTO shasmi.package_alternates (id, org_id, project_id, package_id, code, description)
VALUES (:id, :org, :project, :package, :code, :description)
""")
_ALTS = text("""
SELECT id, package_id, code, description, version FROM shasmi.package_alternates
 WHERE org_id = :org AND package_id = ANY(:ids) AND deleted_at IS NULL ORDER BY code, id
""").bindparams(bindparam("ids", type_=_UUIDS))
_ITEMS_LIVE = text("""
SELECT id, boq_item_id, resource_id FROM shasmi.package_items
 WHERE org_id = :org AND package_id = :package AND deleted_at IS NULL
""")
_ITEM_TOMB = text("""
UPDATE shasmi.package_items SET deleted_at = :at WHERE org_id = :org AND id = ANY(:ids)
""").bindparams(bindparam("ids", type_=_UUIDS))
_ITEM_INSERT = text("""
INSERT INTO shasmi.package_items (id, org_id, package_id, boq_item_id, resource_id)
VALUES (:id, :org, :package, :boq_item_id, :resource_id)
""")
_BOQ_ITEMS = text("""
SELECT id FROM shasmi.boq_nodes
 WHERE org_id = :org AND project_id = :project AND id = ANY(:ids) AND node_type = 'ITEM'
   AND deleted_at IS NULL
""").bindparams(bindparam("ids", type_=_UUIDS))
_RESOURCES = text("""
SELECT id FROM shasmi.project_resources
 WHERE org_id = :org AND project_id = :project AND id = ANY(:ids) AND resource_kind = 'SIMPLE'
   AND deleted_at IS NULL
""").bindparams(bindparam("ids", type_=_UUIDS))
_LEVEL_ROWS = text("""
SELECT i.boq_item_id, i.resource_id,
       coalesce(n.ref_code, r.resource_code) AS ref, coalesce(n.description, r.description) AS description,
       coalesce(n.unit, r.unit) AS unit, coalesce(n.qty, i.required_qty, r.net_qty) AS qty,
       CASE WHEN n.id IS NOT NULL THEN n.net_unit_rate ELSE round(r.base_rate / r.per, 8) END AS own_rate,
       n.path::text AS path, n.sort_key, r.resource_code
  FROM shasmi.package_items i
  LEFT JOIN shasmi.boq_nodes n ON n.org_id = i.org_id AND n.id = i.boq_item_id AND n.deleted_at IS NULL
  LEFT JOIN shasmi.project_resources r
         ON r.org_id = i.org_id AND r.id = i.resource_id AND r.deleted_at IS NULL
 WHERE i.org_id = :org AND i.package_id = :package AND i.deleted_at IS NULL
   AND (n.id IS NOT NULL OR r.id IS NOT NULL)
""")


def package_get(
    s: Session, org: UUID, project: UUID, package: UUID, *, lock: bool = False
) -> dict[str, Any] | None:
    """A live package of the project with its item and quote counts (locked first when `lock`)."""
    p = {"org": org, "project": project, "id": package}
    if lock and s.execute(_PKG_LOCK, p).first() is None:
        return None
    return first_row(s, _PKG_GET, p)


def package_list(
    s: Session, org: UUID, project: UUID, category: str | None, page: tuple[int, int]
) -> list[dict[str, Any]]:
    """A page (limit, offset) of the project's packages by name."""
    p = {"org": org, "project": project, "category": category, "limit": page[0], "offset": page[1]}
    return all_rows(s, _PKG_LIST, p)


def package_insert(s: Session, v: Mapping[str, Any]) -> None:
    """Add a package (DRAFT)."""
    s.execute(_PKG_INSERT, dict(v))


def package_update(s: Session, org: UUID, package: UUID, v: Mapping[str, Any]) -> None:
    """Write a package's name, currency, due date and status."""
    keys = ("name", "currency", "due_date", "status")
    s.execute(_PKG_UPDATE, {k: v[k] for k in keys} | {"org": org, "id": package})


def package_set_status(s: Session, org: UUID, package: UUID, status: str) -> None:
    """Move a package to another status."""
    s.execute(_PKG_STATUS, {"org": org, "id": package, "status": status})


def alternate_insert(s: Session, v: Mapping[str, Any]) -> bool:
    """Add an alternate; False when the code is already used in the package."""
    return insert_unique(s, _ALT_INSERT, dict(v))


def alternates_of(s: Session, org: UUID, packages: Sequence[UUID]) -> list[dict[str, Any]]:
    """The live alternates of these packages, by code."""
    return all_rows(s, _ALTS, {"org": org, "ids": list(packages)}) if packages else []


def boq_items_live(s: Session, org: UUID, project: UUID, ids: Iterable[UUID]) -> set[UUID]:
    """Which of these ids are live BOQ items of the project."""
    return {r.id for r in s.execute(_BOQ_ITEMS, {"org": org, "project": project, "ids": list(ids)})}


# registry-allow-duplicate: same shape, its own statement and table
def resources_live(s: Session, org: UUID, project: UUID, ids: Iterable[UUID]) -> set[UUID]:
    """Which of these ids are live simple resources of the project."""
    return {r.id for r in s.execute(_RESOURCES, {"org": org, "project": project, "ids": list(ids)})}


def items_live(s: Session, org: UUID, package: UUID) -> list[dict[str, Any]]:
    """The package's live item rows (id, boq_item_id, resource_id)."""
    return all_rows(s, _ITEMS_LIVE, {"org": org, "package": package})


def items_tombstone(s: Session, org: UUID, ids: Sequence[UUID], at: datetime) -> None:
    """Take rows out of a package."""
    if ids:
        s.execute(_ITEM_TOMB, {"org": org, "ids": list(ids), "at": at})


def items_insert(s: Session, org: UUID, package: UUID, rows: Iterable[Mapping[str, Any]]) -> None:
    """Put BOQ items or resources in a package (each row: id, boq_item_id, resource_id)."""
    for r in rows:
        s.execute(
            _ITEM_INSERT,
            {
                "id": r["id"],
                "org": org,
                "package": package,
                "boq_item_id": r.get("boq_item_id"),
                "resource_id": r.get("resource_id"),
            },
        )


def level_rows(s: Session, org: UUID, package: UUID) -> list[dict[str, Any]]:
    """The package's items with their BOQ or resource wording, quantity and our own rate, in BOQ order."""
    rows = all_rows(s, _LEVEL_ROWS, {"org": org, "package": package})
    return sorted(rows, key=lambda r: (r["path"] is None, r["path"] or "", r["resource_code"] or ""))


# --- quotes -------------------------------------------------------------------------------------
_Q_GET = text(
    """
SELECT q.id, q.package_id, q.vendor_id, v.name AS vendor_name, q.revision, q.status, q.currency, q.fx_rate,
       q.discount_pct, q.received_at, q.valid_until, q.payment_terms, q.lead_time_days, q.version
  FROM shasmi.quotes q
  JOIN shasmi.packages p ON p.org_id = q.org_id AND p.id = q.package_id AND p.deleted_at IS NULL
  JOIN shasmi.vendors v ON v.org_id = q.org_id AND v.id = q.vendor_id
 WHERE q.org_id = :org AND p.project_id = :project AND q.id = :id AND q.deleted_at IS NULL
"""
)
_Q_LOCK = text(
    "SELECT q.id FROM shasmi.quotes q JOIN shasmi.packages p ON p.org_id = q.org_id AND p.id = q.package_id"
    " WHERE q.org_id = :org AND p.project_id = :project AND q.id = :id AND q.deleted_at IS NULL"
    " FOR UPDATE OF q"
)
_Q_LIST = text(
    """
SELECT q.id, q.package_id, q.vendor_id, v.name AS vendor_name, q.revision, q.status, q.currency, q.fx_rate,
       q.discount_pct, q.received_at, q.valid_until, q.payment_terms, q.lead_time_days, q.version
  FROM shasmi.quotes q
  JOIN shasmi.packages p ON p.org_id = q.org_id AND p.id = q.package_id AND p.deleted_at IS NULL
  JOIN shasmi.vendors v ON v.org_id = q.org_id AND v.id = q.vendor_id
 WHERE q.org_id = :org AND q.package_id = :package AND q.deleted_at IS NULL
 ORDER BY v.name, q.revision DESC, q.id LIMIT :limit OFFSET :offset
"""
)
_Q_ALL = text(
    """
SELECT q.id, q.package_id, q.vendor_id, v.name AS vendor_name, q.revision, q.status, q.currency, q.fx_rate,
       q.discount_pct, q.received_at, q.valid_until, q.payment_terms, q.lead_time_days, q.version
  FROM shasmi.quotes q
  JOIN shasmi.packages p ON p.org_id = q.org_id AND p.id = q.package_id AND p.deleted_at IS NULL
  JOIN shasmi.vendors v ON v.org_id = q.org_id AND v.id = q.vendor_id
 WHERE q.org_id = :org AND q.package_id = :package AND q.deleted_at IS NULL
 ORDER BY v.name, q.vendor_id, q.revision DESC
"""
)
_Q_REV = text("""
SELECT coalesce(max(revision), 0) + 1 FROM shasmi.quotes
 WHERE org_id = :org AND package_id = :package AND vendor_id = :vendor
""")
_Q_INSERT = text("""
INSERT INTO shasmi.quotes (id, org_id, package_id, vendor_id, revision, received_at, valid_until,
       payment_terms, lead_time_days, currency, fx_rate, discount_pct)
VALUES (:id, :org, :package, :vendor, :revision, :received_at, :valid_until, :payment_terms,
        :lead_time_days, :currency, :fx_rate, :discount_pct)
""")
_Q_UPDATE = text("""
UPDATE shasmi.quotes SET fx_rate = :fx_rate, discount_pct = :discount_pct, valid_until = :valid_until,
       status = :status, version = version + 1
 WHERE org_id = :org AND id = :id
""")
_LINES = text(
    """
SELECT id, quote_id, boq_item_id, resource_id, alternate_id, vendor_ref, vendor_desc, vendor_unit, vendor_qty,
       quoted_rate, lump_sum_amount, scope_state, match_status, plug_source, plug_quote_id, gap_allowance,
       version
  FROM shasmi.quote_lines
 WHERE org_id = :org AND quote_id = ANY(:ids) AND deleted_at IS NULL ORDER BY vendor_ref, id
"""
).bindparams(bindparam("ids", type_=_UUIDS))
_LINE_GET = text(
    """
SELECT id, quote_id, boq_item_id, resource_id, alternate_id, vendor_ref, vendor_desc, vendor_unit, vendor_qty,
       quoted_rate, lump_sum_amount, scope_state, match_status, plug_source, plug_quote_id, gap_allowance,
       version
  FROM shasmi.quote_lines
 WHERE org_id = :org AND quote_id = :quote AND id = :id AND deleted_at IS NULL FOR UPDATE
"""
)
_LINE_INSERT = text("""
INSERT INTO shasmi.quote_lines (id, org_id, quote_id, boq_item_id, resource_id, alternate_id, vendor_ref,
       vendor_desc, vendor_unit, vendor_qty, quoted_rate, lump_sum_amount, scope_state, match_status)
VALUES (:id, :org, :quote, :boq_item_id, :resource_id, :alternate_id, :vendor_ref, :vendor_desc, :vendor_unit,
        :vendor_qty, :quoted_rate, :lump_sum_amount, :scope_state, :match_status)
""")
_LINE_UPDATE = text("""
UPDATE shasmi.quote_lines SET boq_item_id = :boq_item_id, alternate_id = :alternate_id,
       scope_state = :scope_state, match_status = :match_status, plug_source = :plug_source,
       plug_quote_id = :plug_quote_id, gap_allowance = :gap_allowance, version = version + 1
 WHERE org_id = :org AND id = :id
""")
_LINE_TOMB = text("""
UPDATE shasmi.quote_lines SET deleted_at = :at, version = version + 1 WHERE org_id = :org AND id = :id
""")
_QUALS = text("""
SELECT quote_id, kind, text, cost_impact FROM shasmi.quote_qualifications
 WHERE org_id = :org AND quote_id = ANY(:ids) AND deleted_at IS NULL ORDER BY kind, id
""").bindparams(bindparam("ids", type_=_UUIDS))
_QUALS_TOMB = text("""
UPDATE shasmi.quote_qualifications SET deleted_at = :at
 WHERE org_id = :org AND quote_id = :quote AND deleted_at IS NULL
""")
_QUAL_INSERT = text("""
INSERT INTO shasmi.quote_qualifications (id, org_id, quote_id, kind, text, cost_impact)
VALUES (:id, :org, :quote, :kind, :text, :cost_impact)
""")
_LINE_KEYS = (
    "id",
    "boq_item_id",
    "resource_id",
    "alternate_id",
    "vendor_ref",
    "vendor_desc",
    "vendor_unit",
    "vendor_qty",
    "quoted_rate",
    "lump_sum_amount",
    "scope_state",
    "match_status",
)


# registry-allow-duplicate: same shape, its own statement and table
def quote_get(
    s: Session, org: UUID, project: UUID, quote: UUID, *, lock: bool = False
) -> dict[str, Any] | None:
    """A live quote in the project, with its vendor's name (locked first when `lock`)."""
    p = {"org": org, "project": project, "id": quote}
    if lock and s.execute(_Q_LOCK, p).first() is None:
        return None
    return first_row(s, _Q_GET, p)


def quote_list(
    s: Session, org: UUID, package: UUID, *, limit: int | None = None, offset: int = 0
) -> list[dict[str, Any]]:
    """The package's quotes by vendor, newest revision first (every quote when `limit` is None)."""
    if limit is None:
        return all_rows(s, _Q_ALL, {"org": org, "package": package})
    return all_rows(s, _Q_LIST, {"org": org, "package": package, "limit": limit, "offset": offset})


def quote_revision_next(s: Session, org: UUID, package: UUID, vendor: UUID) -> int:
    """The revision number a new quote from this vendor on this package takes."""
    return int(s.execute(_Q_REV, {"org": org, "package": package, "vendor": vendor}).scalar_one())


def quote_insert(s: Session, v: Mapping[str, Any]) -> None:
    """Add a quote (RECEIVED)."""
    s.execute(_Q_INSERT, dict(v))


# registry-allow-duplicate: same shape, its own statement and table
def quote_update(s: Session, org: UUID, quote: UUID, v: Mapping[str, Any]) -> None:
    """Write a quote's normalising inputs, validity and status."""
    keys = ("fx_rate", "discount_pct", "valid_until", "status")
    s.execute(_Q_UPDATE, {k: v[k] for k in keys} | {"org": org, "id": quote})


# registry-allow-duplicate: same shape, its own statement and table
def lines_of(s: Session, org: UUID, quotes: Sequence[UUID]) -> list[dict[str, Any]]:
    """The live lines of these quotes."""
    return all_rows(s, _LINES, {"org": org, "ids": list(quotes)}) if quotes else []


def lines_insert(s: Session, org: UUID, quote: UUID, lines: Iterable[Mapping[str, Any]]) -> None:
    """Add quote lines."""
    for ln in lines:
        s.execute(_LINE_INSERT, {k: ln.get(k) for k in _LINE_KEYS} | {"org": org, "quote": quote})


def line_get(s: Session, org: UUID, quote: UUID, line: UUID) -> dict[str, Any] | None:
    """One live line of a quote, locked."""
    return first_row(s, _LINE_GET, {"org": org, "quote": quote, "id": line})


# registry-allow-duplicate: same shape, its own statement and table
def line_update(s: Session, org: UUID, line: UUID, v: Mapping[str, Any]) -> None:
    """Write a line's mapping, scope and plug."""
    keys = (
        "boq_item_id",
        "alternate_id",
        "scope_state",
        "match_status",
        "plug_source",
        "plug_quote_id",
        "gap_allowance",
    )
    s.execute(_LINE_UPDATE, {k: v[k] for k in keys} | {"org": org, "id": line})


def line_tombstone(s: Session, org: UUID, line: UUID, at: datetime) -> None:
    """Remove a quote line (an empty placeholder that a mapped line replaces)."""
    s.execute(_LINE_TOMB, {"org": org, "id": line, "at": at})


# registry-allow-duplicate: same shape, its own statement and table
def quals_of(s: Session, org: UUID, quotes: Sequence[UUID]) -> list[dict[str, Any]]:
    """The live qualifications of these quotes."""
    return all_rows(s, _QUALS, {"org": org, "ids": list(quotes)}) if quotes else []


def quals_replace(
    s: Session, org: UUID, quote: UUID, quals: Iterable[Mapping[str, Any]], at: datetime
) -> None:
    """Replace a quote's qualifications (each with its new id; the old ones are tombstoned)."""
    s.execute(_QUALS_TOMB, {"org": org, "quote": quote, "at": at})
    for q in quals:
        s.execute(
            _QUAL_INSERT,
            {
                "id": q["id"],
                "org": org,
                "quote": quote,
                "kind": q["kind"],
                "text": q["text"],
                "cost_impact": q.get("cost_impact"),
            },
        )


# --- awards and commitments ---------------------------------------------------------------------
_AWARD_INSERT = text("""
INSERT INTO shasmi.awards (id, org_id, package_id, quote_id, boq_item_id, resource_id, alternate_id,
       awarded_rate, kind,
       recommended_by, note, approved_by, approved_at, self_approved, pushed_event_rev, created_at)
VALUES (:id, :org, :package, :quote, :boq_item_id, :resource_id, :alternate_id, :awarded_rate, :kind,
        :recommended_by,
        :note, :approved_by, :approved_at, :self_approved, :pushed_event_rev, :at)
""")
_SOFT_LIVE = text("""
SELECT id, quote_id, recommended_by, note, created_at FROM shasmi.awards
 WHERE org_id = :org AND package_id = :package AND kind = 'SOFT' AND deleted_at IS NULL
   AND boq_item_id IS NULL
   AND resource_id IS NULL AND alternate_id IS NULL
 ORDER BY created_at DESC LIMIT 1
""")
_SOFT_ALTS = text("""
SELECT alternate_id FROM shasmi.awards
 WHERE org_id = :org AND package_id = :package AND kind = 'SOFT' AND deleted_at IS NULL
   AND alternate_id IS NOT NULL
""")
_SOFT_RETIRE = text("""
UPDATE shasmi.awards SET deleted_at = :at, version = version + 1
 WHERE org_id = :org AND package_id = :package AND kind = 'SOFT' AND deleted_at IS NULL
""")
_AWARDED = text("""
SELECT coalesce(boq_item_id, resource_id, alternate_id) AS key FROM shasmi.awards
 WHERE org_id = :org AND package_id = :package AND kind = 'FINAL' AND deleted_at IS NULL
   AND coalesce(boq_item_id, resource_id, alternate_id) IS NOT NULL
""")
_C_INSERT = text("""
INSERT INTO shasmi.commitments (id, org_id, project_id, package_id, vendor_id, award_id, kind, ref, currency,
       amount, created_by, created_at)
VALUES (:id, :org, :project, :package, :vendor, :award, :kind, :ref, :currency, :amount, :by, :at)
""")
_C_GET = text("""
SELECT id, kind, ref, package_id, vendor_id, currency, amount, status, created_at, version
  FROM shasmi.commitments
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL
""")
_C_LIST = text(
    """
SELECT id, kind, ref, package_id, vendor_id, currency, amount, status, created_at, version
  FROM shasmi.commitments
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
 ORDER BY created_at DESC, id LIMIT :limit OFFSET :offset
"""
)


def award_insert(s: Session, v: Mapping[str, Any]) -> None:
    """Add an award row (SOFT recommendation, or FINAL for the whole award or one item or alternate)."""
    keys = (
        "boq_item_id",
        "resource_id",
        "alternate_id",
        "awarded_rate",
        "recommended_by",
        "note",
        "approved_by",
        "approved_at",
        "pushed_event_rev",
    )
    s.execute(
        _AWARD_INSERT,
        {k: v.get(k) for k in keys}
        | {k: v[k] for k in ("id", "org", "package", "quote", "kind", "at")}
        | {"self_approved": bool(v.get("self_approved"))},
    )


def soft_award_live(s: Session, org: UUID, package: UUID) -> dict[str, Any] | None:
    """The package's current soft award with the alternates it names, or None."""
    row = first_row(s, _SOFT_LIVE, {"org": org, "package": package})
    if row is not None:
        row["alternate_ids"] = {
            r.alternate_id for r in s.execute(_SOFT_ALTS, {"org": org, "package": package})
        }
    return row


def soft_award_retire(s: Session, org: UUID, package: UUID, at: datetime) -> None:
    """Withdraw the package's soft award (a new recommendation or the final award replaces it)."""
    s.execute(_SOFT_RETIRE, {"org": org, "package": package, "at": at})


def awarded_keys(s: Session, org: UUID, package: UUID) -> set[UUID]:
    """The BOQ items, resources and alternates of the package already finally awarded."""
    return {r.key for r in s.execute(_AWARDED, {"org": org, "package": package})}


def commitment_insert(s: Session, v: Mapping[str, Any]) -> bool:
    """Add a subcontract or purchase order; False when its reference is already used in the project."""
    return insert_unique(s, _C_INSERT, dict(v))


def commitment_get(s: Session, org: UUID, project: UUID, commitment: UUID) -> dict[str, Any] | None:
    """One live commitment of the project."""
    return first_row(s, _C_GET, {"org": org, "project": project, "id": commitment})


# registry-allow-duplicate: same shape, its own statement and table
def commitment_list(s: Session, org: UUID, project: UUID, *, limit: int, offset: int) -> list[dict[str, Any]]:
    """A page of the project's commitments, newest first."""
    return all_rows(s, _C_LIST, {"org": org, "project": project, "limit": limit, "offset": offset})


# --- the push into the BOQ and resources ---------------------------------------------------------
_BOQ_BEFORE = text("""
SELECT id, pricing_mode, plug_rate, plug_category, lump_sum, rate_override, rate_override_basis, provenance,
       provenance_ref
  FROM shasmi.boq_nodes WHERE org_id = :org AND id = ANY(:ids) AND deleted_at IS NULL FOR UPDATE
""").bindparams(bindparam("ids", type_=_UUIDS))
_BOQ_PUSH = text("""
UPDATE shasmi.boq_nodes SET pricing_mode = 'PLUG', plug_rate = :rate, plug_category = :category,
       lump_sum = NULL, rate_override = NULL, rate_override_basis = NULL, provenance = 'QUOTE',
       provenance_ref = :ref, version = version + 1
 WHERE org_id = :org AND id = :id
""").bindparams(bindparam("ref", type_=JSONB))
_RES_BEFORE = text("""
SELECT id, base_rate, currency, per, rate_source, source_quote_line_id FROM shasmi.project_resources
 WHERE org_id = :org AND id = ANY(:ids) AND deleted_at IS NULL FOR UPDATE
""").bindparams(bindparam("ids", type_=_UUIDS))
_RES_PUSH = text("""
UPDATE shasmi.project_resources SET base_rate = :rate * per, currency = NULL, rate_source = 'QUOTE',
       source_quote_line_id = :line, version = version + 1
 WHERE org_id = :org AND id = :id
""")


def boq_push(
    s: Session, org: UUID, rates: Mapping[UUID, Decimal], category: str, ref: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Price these items as plugs at the awarded rates (provenance QUOTE); returns their rows before."""
    before = all_rows(s, _BOQ_BEFORE, {"org": org, "ids": list(rates)})
    for node, rate in rates.items():
        s.execute(_BOQ_PUSH, {"org": org, "id": node, "rate": rate, "category": category, "ref": dict(ref)})
    return before


def resource_push(s: Session, org: UUID, rates: Mapping[UUID, tuple[Decimal, UUID]]) -> list[dict[str, Any]]:
    """Set resource rates (per unit, project currency) from awarded quote lines; returns rows before."""
    before = all_rows(s, _RES_BEFORE, {"org": org, "ids": list(rates)})
    for rid, (rate, line) in rates.items():
        s.execute(_RES_PUSH, {"org": org, "id": rid, "rate": rate, "line": line})
    return before


# --- vendors ------------------------------------------------------------------------------------
_V_GET = text("""
SELECT id, name, kind, trades, contact->>'name' AS contact_name, contact->>'email' AS contact_email,
       contact->>'phone' AS contact_phone, active, version
  FROM shasmi.vendors
 WHERE org_id = :org AND id = :id AND deleted_at IS NULL
""")
_V_LOCK = text(
    "SELECT id FROM shasmi.vendors WHERE org_id = :org AND id = :id AND deleted_at IS NULL FOR UPDATE"
)
_V_LIST = text("""
SELECT id, name, kind, trades, contact->>'name' AS contact_name, contact->>'email' AS contact_email,
       contact->>'phone' AS contact_phone, active, version
  FROM shasmi.vendors
 WHERE org_id = :org AND deleted_at IS NULL
   AND (CAST(:q AS text) IS NULL OR name ILIKE :q)
   AND (CAST(:trade AS text) IS NULL
        OR EXISTS (SELECT 1 FROM unnest(trades) t WHERE lower(t) = lower(:trade)))
 ORDER BY lower(name), id LIMIT :limit OFFSET :offset
""")
_V_INSERT = text("""
INSERT INTO shasmi.vendors (id, org_id, name, kind, trades, contact)
VALUES (:id, :org, :name, :kind, :trades, :contact)
""").bindparams(bindparam("contact", type_=JSONB))
_V_UPDATE = text("""
UPDATE shasmi.vendors SET name = :name, kind = :kind, trades = :trades, contact = :contact, active = :active,
       version = version + 1
 WHERE org_id = :org AND id = :id
""").bindparams(bindparam("contact", type_=JSONB))


def _contact(v: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v[f"contact_{k}"] for k in ("name", "email", "phone") if v.get(f"contact_{k}") is not None}


def vendor_get(s: Session, org: UUID, vendor: UUID, *, lock: bool = False) -> dict[str, Any] | None:
    """A live directory entry (locked first when `lock`)."""
    p = {"org": org, "id": vendor}
    if lock and s.execute(_V_LOCK, p).first() is None:
        return None
    return first_row(s, _V_GET, p)


def vendor_list(
    s: Session, org: UUID, find: tuple[str | None, str | None], *, limit: int, offset: int
) -> list[dict[str, Any]]:
    """A page of the directory by name, filtered by (a name fragment, a trade)."""
    q, trade = find
    esc = None if q is None else "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    p = {"org": org, "q": esc, "trade": trade, "limit": limit, "offset": offset}
    return all_rows(s, _V_LIST, p)


def vendor_insert(s: Session, org: UUID, vendor: UUID, v: Mapping[str, Any]) -> bool:
    """Add a directory entry; False when a live entry already has this name."""
    p = {
        "id": vendor,
        "org": org,
        "name": v["name"],
        "kind": v["kind"],
        "trades": list(v["trades"]),
        "contact": _contact(v),
    }
    return insert_unique(s, _V_INSERT, p)


def vendor_update(s: Session, org: UUID, vendor: UUID, v: Mapping[str, Any]) -> bool:
    """Write a directory entry; False when another live entry has the new name."""
    p = {
        "id": vendor,
        "org": org,
        "name": v["name"],
        "kind": v["kind"],
        "trades": list(v["trades"]),
        "contact": _contact(v),
        "active": v["active"],
    }
    return insert_unique(s, _V_UPDATE, p)
