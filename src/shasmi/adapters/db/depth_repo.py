"""SQL for track T10 (core depth): price codes and their items, print layouts, crews, and the org seams
(cost codes and their links, library versions, price books). Only live rows (deleted_at IS NULL) count.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.adapters.db._unique import insert_unique

__all__ = [
    "cost_code_get",
    "cost_code_insert",
    "cost_code_links_replace",
    "cost_code_links_version",
    "cost_code_list",
    "crew_get",
    "crew_insert",
    "crew_list",
    "crew_members",
    "crew_members_replace",
    "crew_resources",
    "crew_update",
    "is_crew_resource",
    "item_price_code",
    "item_price_code_set",
    "library_version_exists",
    "library_version_insert",
    "library_version_list",
    "live_node_count",
    "price_book_insert",
    "price_book_list",
    "price_code_get",
    "price_code_insert",
    "price_code_items",
    "price_code_list",
    "price_code_tombstone",
    "price_code_update",
    "print_layout_get",
    "print_layout_set",
    "working_day_hours",
]

_PC_GET = text("""
SELECT p.id, p.code, p.description, p.unit, p.rate, p.version,
       (SELECT count(*) FROM shasmi.price_code_items i
          JOIN shasmi.boq_nodes n ON n.id = i.node_id AND n.org_id = i.org_id AND n.deleted_at IS NULL
         WHERE i.org_id = p.org_id AND i.price_code_id = p.id AND i.deleted_at IS NULL) AS item_count
  FROM shasmi.price_codes p
 WHERE p.org_id = :org AND p.project_id = :project AND p.id = :id AND p.deleted_at IS NULL
""")
_PC_LOCK = text("""
SELECT p.id, p.code, p.description, p.unit, p.rate, p.version, 0 AS item_count FROM shasmi.price_codes p
 WHERE p.org_id = :org AND p.project_id = :project AND p.id = :id AND p.deleted_at IS NULL FOR UPDATE
""")
_PC_LIST = text("""
SELECT p.id, p.code, p.description, p.unit, p.rate, p.version,
       (SELECT count(*) FROM shasmi.price_code_items i
          JOIN shasmi.boq_nodes n ON n.id = i.node_id AND n.org_id = i.org_id AND n.deleted_at IS NULL
         WHERE i.org_id = p.org_id AND i.price_code_id = p.id AND i.deleted_at IS NULL) AS item_count
  FROM shasmi.price_codes p
 WHERE p.org_id = :org AND p.project_id = :project AND p.deleted_at IS NULL
 ORDER BY p.code COLLATE "C", p.id LIMIT :limit OFFSET :offset
""")
_PC_INSERT = text("""
INSERT INTO shasmi.price_codes (id, org_id, project_id, code, description, unit, rate)
VALUES (:id, :org, :project, :code, :description, :unit, :rate)
""")
_PC_UPDATE = text("""
UPDATE shasmi.price_codes SET description = :description, unit = :unit, rate = :rate, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_PC_TOMB = text("UPDATE shasmi.price_codes SET deleted_at = :at WHERE id = :id AND org_id = :org")
_PC_ITEMS = text("""
SELECT i.node_id FROM shasmi.price_code_items i
  JOIN shasmi.boq_nodes n ON n.id = i.node_id AND n.org_id = i.org_id AND n.deleted_at IS NULL
 WHERE i.org_id = :org AND i.price_code_id = :id AND i.deleted_at IS NULL ORDER BY i.node_id
""")
_ITEM_PC = text("""
SELECT price_code_id FROM shasmi.price_code_items
 WHERE org_id = :org AND node_id = :node AND deleted_at IS NULL
""")
_ITEM_PC_SET = text("""
INSERT INTO shasmi.price_code_items (org_id, project_id, price_code_id, node_id)
VALUES (:org, :project, :code, :node)
ON CONFLICT (org_id, node_id) DO UPDATE
   SET price_code_id = EXCLUDED.price_code_id, deleted_at = NULL,
       version = shasmi.price_code_items.version + 1
""")
_ITEM_PC_DROP = text("""
UPDATE shasmi.price_code_items SET deleted_at = :at, version = version + 1
 WHERE org_id = :org AND node_id = :node AND deleted_at IS NULL
""")
_NODE_BUMP = text("UPDATE shasmi.boq_nodes SET version = version + 1 WHERE id = :node AND org_id = :org")

_LAYOUT_GET = text("""
SELECT settings, page_breaks, version FROM shasmi.print_layouts
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_LAYOUT_SET = text("""
INSERT INTO shasmi.print_layouts (org_id, project_id, settings, page_breaks, updated_by, updated_at, version)
VALUES (:org, :project, CAST(:settings AS jsonb), CAST(:breaks AS uuid[]), :user, :at, 2)
ON CONFLICT (org_id, project_id) DO UPDATE
   SET settings = EXCLUDED.settings, page_breaks = EXCLUDED.page_breaks, updated_by = EXCLUDED.updated_by,
       updated_at = EXCLUDED.updated_at, deleted_at = NULL, version = shasmi.print_layouts.version + 1
""")

_LIVE_NODES = text("""
SELECT count(*) FROM shasmi.boq_nodes
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL AND id = ANY(CAST(:ids AS uuid[]))
""")
_LINK_VERSION = text("""
SELECT COALESCE(max(version), 1) FROM shasmi.cost_code_links WHERE org_id = :org AND project_id = :project
""")
_WORKING_DAY = text("SELECT working_day_hours FROM shasmi.org_settings WHERE org_id = :org")
_CREW_GET = text("""
SELECT id, code, name, output_qty, output_unit, per, resource_id, version FROM shasmi.crews
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL
""")
_CREW_LOCK = text("""
SELECT id, code, name, output_qty, output_unit, per, resource_id, version FROM shasmi.crews
 WHERE org_id = :org AND project_id = :project AND id = :id AND deleted_at IS NULL FOR UPDATE
""")
_CREW_LIST = text("""
SELECT id, code, name, output_qty, output_unit, per, resource_id, version FROM shasmi.crews
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
 ORDER BY code COLLATE "C", id LIMIT :limit OFFSET :offset
""")
_CREW_ALL = text("""
SELECT c.id, c.code, c.per, r.resource_code FROM shasmi.crews c
  JOIN shasmi.project_resources r ON r.id = c.resource_id AND r.org_id = c.org_id
 WHERE c.org_id = :org AND c.project_id = :project AND c.deleted_at IS NULL
""")
_CREW_BY_RES = text("""
SELECT id FROM shasmi.crews WHERE org_id = :org AND resource_id = :rid AND deleted_at IS NULL
""")
_CREW_INSERT = text("""
INSERT INTO shasmi.crews (id, org_id, project_id, code, name, output_qty, output_unit, per, resource_id)
VALUES (:id, :org, :project, :code, :name, :output_qty, :output_unit, :per, :resource_id)
""")
_CREW_UPDATE = text("""
UPDATE shasmi.crews SET name = :name, output_qty = :output_qty, output_unit = :output_unit, per = :per,
       version = version + 1
 WHERE id = :id AND org_id = :org
""")
_MEMBERS = text("""
SELECT m.crew_id, m.resource_id, m.count FROM shasmi.crew_members m
 WHERE m.org_id = :org AND m.crew_id = ANY(CAST(:crews AS uuid[])) AND m.deleted_at IS NULL
 ORDER BY m.crew_id, m.id
""")
_MEMBERS_DROP = text("""
UPDATE shasmi.crew_members SET deleted_at = :at, version = version + 1
 WHERE org_id = :org AND crew_id = :crew AND deleted_at IS NULL
""")
_MEMBER_PUT = text("""
INSERT INTO shasmi.crew_members (id, org_id, project_id, crew_id, resource_id, count)
VALUES (:id, :org, :project, :crew, :resource, :count)
ON CONFLICT (org_id, crew_id, resource_id) DO UPDATE
   SET count = EXCLUDED.count, deleted_at = NULL, version = shasmi.crew_members.version + 1
""")

_CC_GET = text("""
SELECT id, scheme, code, name, parent_id, version FROM shasmi.cost_codes
 WHERE org_id = :org AND id = :id AND deleted_at IS NULL
""")
_CC_LIST = text("""
SELECT id, scheme, code, name, parent_id, version FROM shasmi.cost_codes
 WHERE org_id = :org AND deleted_at IS NULL AND (:scheme = '' OR scheme = :scheme)
 ORDER BY scheme, code COLLATE "C", id LIMIT :limit OFFSET :offset
""")
_CC_INSERT = text("""
INSERT INTO shasmi.cost_codes (id, org_id, scheme, code, name, parent_id)
VALUES (:id, :org, :scheme, :code, :name, :parent_id)
""")
_CC_LINKS_DROP = text("""
UPDATE shasmi.cost_code_links SET deleted_at = :at, version = :v
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_CC_LINK_INSERT = text("""
INSERT INTO shasmi.cost_code_links (id, org_id, project_id, cost_code_id, node_id, resource_id, version)
SELECT u.*, :v FROM unnest(CAST(:ids AS uuid[]), CAST(:orgs AS uuid[]), CAST(:projects AS uuid[]),
                     CAST(:codes AS uuid[]), CAST(:nodes AS uuid[]), CAST(:resources AS uuid[])) AS u
""")

_LV_INSERT = text("""
INSERT INTO shasmi.library_versions (id, org_id, label, note, published_by, published_at)
VALUES (:id, :org, :label, :note, :user, :at)
""")
_LV_LIST = text("""
SELECT id, label, note, published_by, published_at FROM shasmi.library_versions
 WHERE org_id = :org AND deleted_at IS NULL
 ORDER BY published_at DESC, id LIMIT :limit OFFSET :offset
""")
_LV_GET = text(
    "SELECT id FROM shasmi.library_versions WHERE org_id = :org AND id = :id AND deleted_at IS NULL"
)
_PB_INSERT = text("""
INSERT INTO shasmi.price_books (id, org_id, name, region, currency, library_version_id)
VALUES (:id, :org, :name, :region, :currency, :library_version_id)
""")
_PB_LIST = text("""
SELECT id, name, region, currency, library_version_id, version FROM shasmi.price_books
 WHERE org_id = :org AND deleted_at IS NULL
 ORDER BY name COLLATE "C", id LIMIT :limit OFFSET :offset
""")


def price_code_get(
    s: Session, org: UUID, project: UUID, pc: UUID, *, lock: bool = False
) -> dict[str, Any] | None:
    """One live price code with its item count (locked: count left 0, read it again after the write)."""
    return first_row(s, _PC_LOCK if lock else _PC_GET, {"org": org, "project": project, "id": pc})


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def price_code_list(s: Session, org: UUID, project: UUID, limit: int, offset: int) -> list[dict[str, Any]]:
    """A page of the project's live price codes by code."""
    return all_rows(s, _PC_LIST, {"org": org, "project": project, "limit": limit, "offset": offset})


def price_code_insert(s: Session, row: Mapping[str, Any]) -> bool:
    """Insert a price code; False when the code is taken in this project."""
    return insert_unique(s, _PC_INSERT, row)


def price_code_update(s: Session, org: UUID, pc: UUID, v: Mapping[str, Any]) -> None:
    """Write a price code's description, unit and rate."""
    s.execute(_PC_UPDATE, {k: v[k] for k in ("description", "unit", "rate")} | {"id": pc, "org": org})


def price_code_tombstone(s: Session, org: UUID, pc: UUID, at: datetime) -> None:
    """Remove a price code."""
    s.execute(_PC_TOMB, {"id": pc, "org": org, "at": at})


def price_code_items(s: Session, org: UUID, pc: UUID) -> list[UUID]:
    """The live items on a price code."""
    return [r["node_id"] for r in all_rows(s, _PC_ITEMS, {"org": org, "id": pc})]


def item_price_code(s: Session, org: UUID, node: UUID) -> UUID | None:
    """The price code an item is on, if any."""
    row = first_row(s, _ITEM_PC, {"org": org, "node": node})
    return None if row is None else UUID(str(row["price_code_id"]))


def item_price_code_set(s: Session, org: UUID, v: Mapping[str, Any]) -> None:
    """Put an item on a price code or take it off (v: project, node, code or None, at) and bump the item's
    version."""
    if v["code"] is None:
        s.execute(_ITEM_PC_DROP, {"org": org, "node": v["node"], "at": v["at"]})
    else:
        s.execute(_ITEM_PC_SET, {"org": org, "project": v["project"], "code": v["code"], "node": v["node"]})
    s.execute(_NODE_BUMP, {"org": org, "node": v["node"]})


def print_layout_get(s: Session, org: UUID, project: UUID) -> dict[str, Any] | None:
    """The project's print layout row (settings, page_breaks, version), if one was set."""
    return first_row(s, _LAYOUT_GET, {"org": org, "project": project})


def print_layout_set(s: Session, org: UUID, project: UUID, v: Mapping[str, Any]) -> None:
    """Write the project's print layout, one row per project (v: settings, breaks, user, at)."""
    s.execute(
        _LAYOUT_SET,
        {"org": org, "project": project, "settings": json.dumps(dict(v["settings"]), sort_keys=True),
         "breaks": [str(b) for b in v["breaks"]], "user": v["user"], "at": v["at"]},
    )  # fmt: skip


def live_node_count(s: Session, org: UUID, project: UUID, ids: Sequence[UUID]) -> int:
    """How many of these ids are live BOQ nodes of the project."""
    return int(
        s.execute(_LIVE_NODES, {"org": org, "project": project, "ids": [str(i) for i in ids]}).scalar_one()
    )


def working_day_hours(s: Session, org: UUID) -> Decimal | None:
    """The company's working day in hours (org_settings), or None when it has no settings row."""
    v = s.scalar(_WORKING_DAY, {"org": org})
    return None if v is None else Decimal(v)


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def crew_get(
    s: Session, org: UUID, project: UUID, crew: UUID, *, lock: bool = False
) -> dict[str, Any] | None:
    """One live crew."""
    return first_row(s, _CREW_LOCK if lock else _CREW_GET, {"org": org, "project": project, "id": crew})


# registry-allow-duplicate: one-line wrapper per table; the statement differs
def crew_list(s: Session, org: UUID, project: UUID, limit: int, offset: int) -> list[dict[str, Any]]:
    """A page of the project's live crews by code."""
    return all_rows(s, _CREW_LIST, {"org": org, "project": project, "limit": limit, "offset": offset})


def crew_resources(s: Session, org: UUID, project: UUID) -> list[dict[str, Any]]:
    """Every live crew with the code of the complex resource it prices through."""
    return all_rows(s, _CREW_ALL, {"org": org, "project": project})


def is_crew_resource(s: Session, org: UUID, rid: UUID) -> bool:
    """Whether a resource is a live crew's own complex resource (changed only through the crew)."""
    return first_row(s, _CREW_BY_RES, {"org": org, "rid": rid}) is not None


def crew_insert(s: Session, row: Mapping[str, Any]) -> bool:
    """Insert a crew; False when its code is taken in this project."""
    return insert_unique(s, _CREW_INSERT, row)


def crew_update(s: Session, org: UUID, crew: UUID, v: Mapping[str, Any]) -> None:
    """Write a crew's name and output."""
    keys = ("name", "output_qty", "output_unit", "per")
    s.execute(_CREW_UPDATE, {k: v[k] for k in keys} | {"id": crew, "org": org})


def crew_members(s: Session, org: UUID, crews: Sequence[UUID]) -> list[dict[str, Any]]:
    """The live members of these crews (crew_id, resource_id, count)."""
    return all_rows(s, _MEMBERS, {"org": org, "crews": [str(c) for c in crews]})


def crew_members_replace(s: Session, org: UUID, v: Mapping[str, Any], at: datetime) -> None:
    """Replace a crew's members (v: project, crew, members as (row id, resource id, count) triples)."""
    project, crew = v["project"], v["crew"]
    s.execute(_MEMBERS_DROP, {"org": org, "crew": crew, "at": at})
    for mid, resource, count in v["members"]:
        s.execute(
            _MEMBER_PUT,
            {"id": mid, "org": org, "project": project, "crew": crew, "resource": resource, "count": count},
        )


def cost_code_get(s: Session, org: UUID, cc: UUID) -> dict[str, Any] | None:
    """One live company cost code."""
    return first_row(s, _CC_GET, {"org": org, "id": cc})


def cost_code_list(
    s: Session, org: UUID, scheme: str | None, limit: int, offset: int
) -> list[dict[str, Any]]:
    """A page of the company's live cost codes, optionally of one scheme."""
    return all_rows(s, _CC_LIST, {"org": org, "scheme": scheme or "", "limit": limit, "offset": offset})


def cost_code_insert(s: Session, row: Mapping[str, Any]) -> bool:
    """Insert a cost code; False when the code is taken in its scheme."""
    return insert_unique(s, _CC_INSERT, row)


def cost_code_links_version(s: Session, org: UUID, project: UUID) -> int:
    """The version of the project's cost code links (1 before any): the highest row version, live or not."""
    return int(s.scalar(_LINK_VERSION, {"org": org, "project": project}) or 1)


def cost_code_links_replace(
    s: Session, org: UUID, project: UUID, links: Sequence[Mapping[str, Any]], at: datetime
) -> None:
    """Replace the project's cost code links (id, cost_code_id, node_id, resource_id each); every row the
    replace touches gets the next links version, so the version moves by one per replace."""
    v = cost_code_links_version(s, org, project) + 1
    s.execute(_CC_LINKS_DROP, {"org": org, "project": project, "at": at, "v": v})
    if not links:
        return

    def col(k: str) -> list[str | None]:
        return [None if ln[k] is None else str(ln[k]) for ln in links]

    s.execute(
        _CC_LINK_INSERT,
        {"ids": col("id"), "orgs": [str(org)] * len(links), "projects": [str(project)] * len(links),
         "codes": col("cost_code_id"), "nodes": col("node_id"), "resources": col("resource_id"), "v": v},
    )  # fmt: skip


def library_version_insert(s: Session, row: Mapping[str, Any]) -> bool:
    """Record a published library version; False when its label is taken."""
    return insert_unique(s, _LV_INSERT, row)


def library_version_exists(s: Session, org: UUID, lv: UUID) -> bool:
    """Whether a live library version exists."""
    return first_row(s, _LV_GET, {"org": org, "id": lv}) is not None


def library_version_list(s: Session, org: UUID, limit: int, offset: int) -> list[dict[str, Any]]:
    """A page of published library versions, newest first."""
    return all_rows(s, _LV_LIST, {"org": org, "limit": limit, "offset": offset})


def price_book_insert(s: Session, row: Mapping[str, Any]) -> bool:
    """Insert a price book; False when its name is taken."""
    return insert_unique(s, _PB_INSERT, row)


def price_book_list(s: Session, org: UUID, limit: int, offset: int) -> list[dict[str, Any]]:
    """A page of the company's price books by name."""
    return all_rows(s, _PB_LIST, {"org": org, "limit": limit, "offset": offset})
