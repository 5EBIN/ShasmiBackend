"""Permission catalogue: the one list of permission keys, matching the seed in migration 0001.

Rules (checked by tools/gates/rbac_gate.py): every key has scope, tier and external_ok; keys ending in
approve, certify, lock, award or open are CRITICAL; CRITICAL keys are never external_ok.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

__all__ = ["ANY_SCOPE_KEYS", "APPROVAL_KEYS", "PERMISSIONS", "STEP_UP_WRITE_KEYS", "Perm"]


@dataclass(frozen=True, slots=True)
class Perm:
    """One permission key's metadata."""

    scope: Literal["ORG", "PROJECT"]
    tier: Literal["LOW", "HIGH", "CRITICAL"]
    external_ok: bool
    module: str = ""
    field_class: str | None = None


PERMISSIONS = {  # plain assignment: the RBAC gate reads it with ast
    "ipc.prepare": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="post_contract"),
    "ipc.certify": Perm(scope="PROJECT", tier="CRITICAL", external_ok=False, module="post_contract"),
    "library.rate.propose": Perm(scope="ORG", tier="LOW", external_ok=False, module="library"),
    "library.rate.approve": Perm(scope="ORG", tier="CRITICAL", external_ok=False, module="library"),
    "library.read": Perm(scope="ORG", tier="LOW", external_ok=False, module="library"),  # 0020
    "award.recommend": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="procurement"),
    "award.approve": Perm(scope="PROJECT", tier="CRITICAL", external_ok=False, module="procurement"),
    "variation.raise": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="post_contract"),
    "variation.approve": Perm(scope="PROJECT", tier="CRITICAL", external_ok=False, module="post_contract"),
    "quote.submit": Perm(scope="PROJECT", tier="LOW", external_ok=True, module="procurement"),
    "cost.net.read": Perm(
        scope="PROJECT", tier="HIGH", external_ok=False, module="boq", field_class="NET_COST"
    ),
    "margin.read": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="boq", field_class="MARGIN"),
    # 0007: Sprint 1 modules (RBAC design section 4). BOQ keys are checked on the bill (BILL grants work).
    "project.read": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="project"),
    "project.create": Perm(scope="ORG", tier="LOW", external_ok=False, module="project"),
    "project.edit": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="project"),
    "project.archive": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="project"),
    "boq.structure.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="boq"),
    "boq.qty.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="boq"),
    "boq.rate.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="boq"),
    "ra.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="boq"),
    "markup.edit": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="boq"),
    "estimate.prepare": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="boq"),
    "estimate.lock": Perm(scope="PROJECT", tier="CRITICAL", external_ok=False, module="boq"),
    "sync.checkout": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="sync"),
    "suggestion.accept": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="ml"),
    # 0012: the company admin area (design section 4). Owners/Admins get these from their org tier.
    "org.members.manage": Perm(scope="ORG", tier="CRITICAL", external_ok=False, module="admin"),
    "org.roles.manage": Perm(scope="ORG", tier="CRITICAL", external_ok=False, module="admin"),
    "org.units.manage": Perm(scope="ORG", tier="CRITICAL", external_ok=False, module="admin"),
    "org.policies.manage": Perm(scope="ORG", tier="CRITICAL", external_ok=False, module="admin"),
    "org.sso.manage": Perm(scope="ORG", tier="CRITICAL", external_ok=False, module="admin"),
    "support.grant": Perm(scope="ORG", tier="CRITICAL", external_ok=False, module="admin"),
    "org.billing": Perm(scope="ORG", tier="CRITICAL", external_ok=False, module="admin"),
    "org.audit.read": Perm(scope="ORG", tier="HIGH", external_ok=False, module="admin"),
    "support.identity.verify": Perm(scope="ORG", tier="HIGH", external_ok=False, module="admin"),
    "project.move": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="project"),
    "project.members.manage": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="project"),
    "finance.read": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="post_contract"),
    "payment.record": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="post_contract"),
    "tender.docs.issue": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="procurement"),
    # 0022: Sprint 3 contracts v3 (bid leveling, contract and IPC, takeoff, cash flow, cost codes).
    "procurement.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="procurement"),
    "vendor.manage": Perm(scope="ORG", tier="LOW", external_ok=False, module="procurement"),
    "contract.edit": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="post_contract"),
    "contract.lock": Perm(scope="PROJECT", tier="CRITICAL", external_ok=False, module="post_contract"),
    "measurement.record": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="post_contract"),
    "claim.manage": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="post_contract"),
    "takeoff.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="takeoff"),
    "takeoff.read": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="takeoff"),  # 0027
    "cashflow.edit": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="schedule"),
    "costcode.manage": Perm(scope="ORG", tier="LOW", external_ok=False, module="boq"),
}

# Approval keys: whoever holds one is on the MFA floor (platform/authz/mfa.py).
# Held in any internal grant (any scope) these count company-wide: the company library is shared, so an
# estimator granted on one project still prices from it (0020, Sebin Dec 25). RLS mirrors this.
ANY_SCOPE_KEYS = frozenset({"library.read"})
APPROVAL_KEYS = frozenset(k for k in PERMISSIONS if k.endswith((".approve", ".certify", ".lock")))
# Changes under these keys need aal2 and a sign-in in the last 15 minutes (auth audit item 10): every
# CRITICAL key (members, roles, branches, rules, SSO, support, billing, approvals), plus project role
# changes, which give roles like an org admin does.
STEP_UP_WRITE_KEYS = frozenset(k for k, p in PERMISSIONS.items() if p.tier == "CRITICAL") | {
    "project.members.manage"
}
