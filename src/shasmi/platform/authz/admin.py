"""Checks before granting: separation of duties across a person's grants, and what a grantor may give.

The database already refuses a role that holds both halves of an SoD pair and external roles with
internal keys (guard triggers). These checks cover what one row can't see: a person holding the two
halves through different roles on overlapping scopes, delegations included (RT-03), and a grantor
giving keys they don't hold there (RT-04).
"""

from __future__ import annotations

from collections.abc import Iterable

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz.catalogue import PERMISSIONS
from shasmi.platform.authz.grants import Grant, Resource, unit_contains

__all__ = ["SOD_PAIRS", "check_grantable", "check_sod", "overlaps", "scope_resource"]

SOD_PAIRS: frozenset[tuple[str, str]] = frozenset(  # matches the sod_rules seed in migration 0001
    {
        ("ipc.prepare", "ipc.certify"),
        ("library.rate.propose", "library.rate.approve"),
        ("award.recommend", "award.approve"),
        ("variation.raise", "variation.approve"),
    }
)


def scope_resource(g: Grant) -> Resource:
    """The scope node of a grant, as a Resource."""
    match g.scope_kind:
        case "ORG":
            return Resource(g.org_id)
        case "UNIT":
            return Resource(g.org_id, unit_path=g.unit_path)
        case "PROJECT":
            return Resource(g.org_id, project_id=g.scope_id)
        case "PACKAGE":
            return Resource(g.org_id, project_id=g.scope_project_id, package_id=g.scope_id)
        case "BILL":
            return Resource(g.org_id, project_id=g.scope_project_id, bill_id=g.scope_id)
    raise AssertionError(g.scope_kind)  # pragma: no cover


def _within(a: Grant, b: Grant) -> bool:
    """a's scope node is b's node or below it. Units need the project's unit path, so a UNIT grant is
    treated as overlapping every project scope in the org (conservative)."""
    if b.scope_kind == "UNIT" and a.scope_kind in ("PROJECT", "PACKAGE", "BILL"):
        return True
    if b.scope_kind == "UNIT" and a.scope_kind == "UNIT":
        return b.unit_path is not None and unit_contains(b.unit_path, a.unit_path)
    return b.covers(scope_resource(a))


def overlaps(a: Grant, b: Grant) -> bool:
    """Two grants share at least one node of the scope tree."""
    return a.org_id == b.org_id and (_within(a, b) or _within(b, a))


def check_sod(existing: Iterable[Grant], new: Grant, pairs: frozenset[tuple[str, str]] = SOD_PAIRS) -> None:
    """Refuse a grant that would let one person hold both keys of a pair on overlapping scopes."""
    for a, b in pairs:
        if a in new.permissions and b in new.permissions:
            raise ShasmiError(
                ProblemType.AUTHZ_DENIED, "Separation of duties", f"one role can't hold {a} and {b}"
            )
    for g in existing:
        if not overlaps(g, new):
            continue
        for a, b in pairs:
            if (a in g.permissions and b in new.permissions) or (b in g.permissions and a in new.permissions):
                raise ShasmiError(
                    ProblemType.AUTHZ_DENIED,
                    "Separation of duties",
                    f"one person can't hold both {a} and {b} on the same scope",
                )


def check_grantable(grantor: Iterable[Grant], new: Grant, *, manages_members: bool = False) -> None:
    """A grantor gives only keys they hold at that scope. A member manager (Owner/Admin) may give
    keys they lack, except CRITICAL ones (RT-04: no escalation to approvals they couldn't make)."""
    held: set[str] = set()
    target = scope_resource(new)
    for g in grantor:
        if g.covers(target):
            held |= g.permissions
    missing = sorted(k for k in new.permissions if k not in held)
    crit = [k for k in missing if (p := PERMISSIONS.get(k)) is None or p.tier == "CRITICAL"]
    if crit or (missing and not manages_members):
        raise ShasmiError(
            ProblemType.AUTHZ_DENIED,
            "You can only give permissions you hold here",
            ", ".join(crit or missing),
        )
