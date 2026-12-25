"""Grants and the scope tree: ORG > UNIT > PROJECT > PACKAGE | BILL.

A grant gives one role's permissions on one scope node; it covers that node and everything below it,
never a sibling or a parent (RBAC design section 2). Pure functions: the DB adapter loads the rows.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from shasmi.platform.authz.catalogue import ANY_SCOPE_KEYS

__all__ = ["Grant", "Resource", "ScopeKind", "effective_keys", "unit_contains"]

ScopeKind = Literal["ORG", "UNIT", "PROJECT", "PACKAGE", "BILL"]


def unit_contains(ancestor: str, path: str | None) -> bool:
    """True when ltree `path` equals `ancestor` or lies under it ('uae' contains 'uae.dubai')."""
    return path is not None and (path == ancestor or path.startswith(ancestor + "."))


@dataclass(frozen=True, slots=True)
class Resource:
    """What a request acts on, resolved through its parent path (the API never trusts the client's ids).

    `unit_path` is the ltree path of the project's unit (or of the unit itself for a UNIT resource);
    `bill_id` is the BILL node that contains the target row, if any.
    """

    org_id: UUID
    project_id: UUID | None = None
    unit_path: str | None = None
    package_id: UUID | None = None
    bill_id: UUID | None = None

    @property
    def level(self) -> ScopeKind:
        """The deepest scope level this resource names."""
        if self.package_id is not None:
            return "PACKAGE"
        if self.bill_id is not None:
            return "BILL"
        if self.project_id is not None:
            return "PROJECT"
        return "UNIT" if self.unit_path is not None else "ORG"


@dataclass(frozen=True, slots=True)
class Grant:
    """One live role assignment (or delegation) with the role's permission keys."""

    org_id: UUID
    scope_kind: ScopeKind
    scope_id: UUID
    permissions: frozenset[str]
    role_id: UUID | None = None  # None for a delegation
    audience: Literal["INTERNAL", "EXTERNAL"] = "INTERNAL"
    unit_path: str | None = None  # the scope node's unit: the unit itself (UNIT) or the project's unit
    scope_project_id: UUID | None = None  # PACKAGE and BILL grants: their project
    valid_until: datetime | None = None
    delegated_by: UUID | None = None
    tags: frozenset[str] = field(default_factory=frozenset)

    def covers(self, r: Resource) -> bool:
        """Whether this grant's scope node is the resource's node or an ancestor of it."""
        if r.org_id != self.org_id:
            return False
        if self.scope_kind == "UNIT":
            return self.unit_path is not None and unit_contains(self.unit_path, r.unit_path)
        node = {"PROJECT": r.project_id, "PACKAGE": r.package_id, "BILL": r.bill_id}.get(self.scope_kind)
        return self.scope_kind == "ORG" or (node is not None and node == self.scope_id)


def effective_keys(grants: Iterable[Grant], resource: Resource) -> frozenset[str]:
    """Union of the permissions of every grant that covers the resource, plus ANY_SCOPE_KEYS held in
    any internal grant of the resource's organisation."""
    keys: set[str] = set()
    for g in grants:
        if g.covers(resource):
            keys |= g.permissions
        elif g.org_id == resource.org_id and g.audience == "INTERNAL":
            keys |= g.permissions & ANY_SCOPE_KEYS
    return frozenset(keys)
