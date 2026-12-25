"""Org tiers: the Owner / Admin / Billing level kept on org_memberships.org_role.

The database already guards this level (shasmi_priv.add_membership / change_membership): only an Owner
makes or changes an Owner, nobody changes their own tier, and an org always keeps one active Owner.
Here each tier becomes one ORG-wide grant of the admin keys, loaded per request like any other grant,
so routes check permissions (`org.members.manage`), never tier names (RBAC gate RB-03).
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from shasmi.platform.authz.grants import Grant

__all__ = [
    "SUPPORT_ONLY_KEYS",
    "TIERS",
    "TIER_KEYS",
    "Tier",
    "can_manage_tier",
    "grants_anything",
    "tier_audience",
    "tier_grant",
]

Tier = Literal["OWNER", "ADMIN", "BILLING", "MEMBER", "EXTERNAL"]
TIERS: tuple[Tier, ...] = ("OWNER", "ADMIN", "BILLING", "MEMBER", "EXTERNAL")

_ADMIN = frozenset(
    {
        "org.members.manage",
        "org.roles.manage",
        "org.units.manage",
        "org.policies.manage",
        "org.sso.manage",
        "org.audit.read",
    }
)
# Held only by Shasmi support under a READ_WRITE grant (never a tier, never a role): finishing the identity
# check of a lost-factor reset (0016).
SUPPORT_ONLY_KEYS = frozenset({"support.identity.verify"})
# Design section 5: Owner and Admin run the system but hold no commercial approval keys by default.
TIER_KEYS: dict[str, frozenset[str]] = {
    "OWNER": _ADMIN | {"support.grant", "org.billing"},
    "ADMIN": _ADMIN,
    "BILLING": frozenset({"org.billing"}),
}


def tier_grant(org_id: UUID, tier: str) -> Grant | None:
    """The ORG-wide grant a tier carries, or None for MEMBER and EXTERNAL."""
    keys = TIER_KEYS.get(tier)
    return None if not keys else Grant(org_id, "ORG", org_id, keys, tags=frozenset({f"tier:{tier}"}))


def can_manage_tier(caller: str | None, target: str | None) -> bool:
    """Only an Owner touches an Owner (their tier, their grants, their membership)."""
    return target != "OWNER" or caller == "OWNER"


def tier_audience(tier: str | None) -> Literal["INTERNAL", "EXTERNAL"]:
    """EXTERNAL members take only EXTERNAL roles, and the other way round."""
    return "EXTERNAL" if tier == "EXTERNAL" else "INTERNAL"


def grants_anything(tier: str | None) -> bool:
    """An Owner may give any role, approval keys included, but never to themselves (Sebin, Dec 25)."""
    return tier == "OWNER"
