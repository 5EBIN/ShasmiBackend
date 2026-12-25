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
from shasmi.platform.authz.grants import Grant, Resource

__all__ = ["SOD_PAIRS", "check_grantable", "check_sod", "overlaps", "scope_resource"]

SOD_PAIRS: frozenset[tuple[str, str]] = frozenset(  # matches the sod_rules seed (0001, 0007)
    {
        ("ipc.prepare", "ipc.certify"),
        ("library.rate.propose", "library.rate.approve"),
        ("award.recommend", "award.approve"),
        ("variation.raise", "variation.approve"),
        ("estimate.prepare", "estimate.lock"),  # 0007
    }
)


def scope_resource(g: Grant) -> Resource:
    """The scope node of a grant, as a Resource (with its unit path, so UNIT grants above it cover it)."""
    if g.scope_kind == "ORG":
        return Resource(g.org_id)
    if g.scope_kind == "UNIT":
        return Resource(g.org_id, unit_path=g.unit_path)
    project = g.scope_id if g.scope_kind == "PROJECT" else g.scope_project_id
    return Resource(
        g.org_id,
        project_id=project,
        unit_path=g.unit_path,
        package_id=g.scope_id if g.scope_kind == "PACKAGE" else None,
        bill_id=g.scope_id if g.scope_kind == "BILL" else None,
    )


def _within(a: Grant, b: Grant) -> bool:
    """a's scope node is b's node or below it. A project-level grant whose unit isn't known is treated
    as under every UNIT grant (conservative for SoD)."""
    if b.scope_kind == "UNIT" and a.scope_kind != "ORG" and a.unit_path is None:
        return a.scope_kind != "UNIT"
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


def check_grantable(
    grantor: Iterable[Grant], new: Grant, *, manages_members: bool = False, top: bool = False
) -> None:
    """What a grantor may give (Sebin's grant hierarchy, Dec 25; design section 9):
    top (Owner): any key, approvals included (no self-grants: the database refuses those);
    manages_members (Admin): any key except CRITICAL ones they don't hold;
    everyone else (project or branch administrators): only keys they hold at that scope (RT-04)."""
    if top:
        return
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
