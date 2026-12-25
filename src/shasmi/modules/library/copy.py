"""Copy resources (with their whole recipe tree) from one project into another, matched by code.

Used by the company template copy (MASTER -> project), library promotions (project -> MASTER) and
worksheet copies between projects. A code the target already has is kept unless `overwrite`; a complex
resource brings every child its recipe needs. A resource with no own currency is priced in its project's
currency, so when the two projects' currencies differ the copy names that currency explicitly.
The caller reprices the target afterwards (the engine refuses cycles and missing exchange rates).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from shasmi.adapters.db import library_repo, resource_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules.order import key_after
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["Copied", "How", "Side", "copy_resources"]

_FIELDS = (
    "resource_code",
    "resource_kind",
    "category",
    "description",
    "unit",
    "base_rate",
    "currency",
    "per",
)


@dataclass(frozen=True, slots=True)
class Side:
    """One end of a copy: the project id and its currency."""

    id: UUID
    currency: str


@dataclass(frozen=True, slots=True)
class How:
    """How to copy: `overwrite` replaces every matching target resource, `overwrite_codes` only those
    codes (a promotion replaces the promoted resource and keeps the library's own children);
    `from_master` marks the copies' rate source MASTER with the library resource they came from."""

    overwrite: bool = False
    overwrite_codes: frozenset[str] = frozenset()
    from_master: bool = False


@dataclass(slots=True)
class Copied:
    """What a copy did: target ids by code, and the codes added, overwritten and kept."""

    ids: dict[str, UUID] = field(default_factory=dict)
    added: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)


def _closure(
    codes: Iterable[str], by_code: Mapping[str, Any], children: Mapping[UUID, list[Any]]
) -> list[str]:
    seen: list[str] = []
    stack = list(codes)
    while stack:
        code = stack.pop()
        if code in seen:
            continue
        if code not in by_code:
            raise ShasmiError(ProblemType.NOT_FOUND, "Not found", f"resource {code}")
        seen.append(code)
        stack.extend(ln["child_code"] for ln in children.get(by_code[code]["id"], ()))
    return sorted(seen)


def copy_resources(
    uow: UnitOfWork, src: Side, dst: Side, codes: Iterable[str] | None = None, how: How = How()
) -> Copied:
    """Copy `codes` (None = all) and their recipe children from `src` into `dst`, as `how` says."""
    s, org = uow.session, uow.caller.org_id
    src_rows = {r["resource_code"]: r for r in library_repo.project_resources(s, org, src.id)}
    children: dict[UUID, list[Any]] = {}
    for ln in library_repo.project_recipes(s, org, src.id):
        children.setdefault(ln["parent_resource_id"], []).append(ln)
    wanted = _closure(src_rows if codes is None else codes, src_rows, children)
    dst_rows = {r["resource_code"]: r for r in library_repo.project_resources(s, org, dst.id)}
    replace = how.overwrite_codes
    out, recipes = Copied(), []
    for code in wanted:
        row = src_rows[code]
        values = {k: row[k] for k in _FIELDS}
        if values["currency"] is None and src.currency != dst.currency:
            values["currency"] = src.currency
        if values["currency"] == dst.currency:
            values["currency"] = None
        have = dst_rows.get(code)
        if have is None:
            rid = new_id()
            if not resource_repo.resource_insert(s, values | {"id": rid, "org": org, "project": dst.id}):
                raise ShasmiError(ProblemType.VALIDATION, "This resource code is already used", code)
            out.added.append(code)
        elif how.overwrite or code in replace:
            if have["resource_kind"] != row["resource_kind"]:
                raise ShasmiError(
                    ProblemType.VALIDATION, "A resource can't change between simple and complex", code
                )
            rid = have["id"]
            resource_repo.resource_update(s, org, rid, values)
            resource_repo.resource_tombstone_recipe(s, org, rid, uow.now())
            out.replaced.append(code)
        else:
            out.ids[code] = have["id"]
            out.kept.append(code)
            continue
        out.ids[code] = rid
        recipes.append((rid, row["id"]))
        if how.from_master:
            library_repo.resource_set_source(s, org, rid, "MASTER", row["id"])
    for rid, src_id in recipes:
        keys = [
            str(k["sort_key"]) for k in resource_repo.recipe_keys(s, org, rid)
        ]  # removed lines keep theirs
        for ln in children.get(src_id, ()):
            keys.append(key_after(keys, keys[-1] if keys else None))
            child = out.ids[ln["child_code"]]
            resource_repo.recipe_insert(
                s,
                {"id": new_id(), "org": org, "project": dst.id, "parent": rid, "child": child,
                 "formula_expr": ln["formula_expr"], "wastage_pct": ln["wastage_pct"], "sort_key": keys[-1]},
            )  # fmt: skip
    return out
