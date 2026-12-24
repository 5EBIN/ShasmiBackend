"""require(): the one permission decision (RBAC design section 7, step 2).

effective = union of live grants covering the resource
            - context removals (READ_ONLY strips writes, DENY_* strips all, STEP_UP blocks until aal2)
            - actor caps (AI never CRITICAL; SUPPORT READ grants read only, READ_WRITE never CRITICAL).
CRITICAL keys always need aal2. Postgres RLS and triggers stay the floor underneath.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz.catalogue import PERMISSIONS, Perm
from shasmi.platform.authz.grants import Grant, Resource, effective_keys
from shasmi.platform.authz.policies import AccessContext, Outcome, Policy, evaluate
from shasmi.platform.envelope import ActorKind

__all__ = ["Decision", "Principal", "decide", "is_read_key", "require_decision"]


def is_read_key(key: str) -> bool:
    """Read keys end in `.read`; everything else changes something."""
    return key.endswith(".read")


@dataclass(frozen=True, slots=True)
class Principal:
    """Everything a decision needs about the caller, loaded per request (never from token claims)."""

    org_id: UUID
    user_id: UUID | None
    kind: ActorKind
    grants: tuple[Grant, ...]
    context: AccessContext
    policies: tuple[Policy, ...] = ()
    support_scope: Literal["READ", "READ_WRITE"] | None = None
    authz_epoch: int = 0

    @property
    def role_ids(self) -> frozenset[UUID]:
        """Roles the caller holds anywhere in the org (policies target roles)."""
        return frozenset(g.role_id for g in self.grants if g.role_id is not None)


@dataclass(frozen=True, slots=True)
class Decision:
    """Result of one check. `reason` is safe to show the user."""

    allowed: bool
    key: str
    reason: str = ""
    step_up: bool = False
    policy_id: UUID | None = None
    field_classes: frozenset[str] = field(default_factory=frozenset)


def _keys(p: Principal, resource: Resource) -> frozenset[str]:
    if p.kind is ActorKind.SUPPORT:
        if p.support_scope is None:
            return frozenset()
        return frozenset(
            k
            for k, perm in PERMISSIONS.items()
            if perm.tier != "CRITICAL" and (p.support_scope == "READ_WRITE" or is_read_key(k))
        )
    return effective_keys(p.grants, resource)


def _allowed_keys(p: Principal, resource: Resource, outcome: Outcome) -> frozenset[str]:
    keys = _keys(p, resource)
    if outcome.effect in ("DENY_ACCESS", "DENY_SIGNIN"):
        return frozenset()
    if outcome.effect == "READ_ONLY":
        keys = frozenset(k for k in keys if is_read_key(k))
    if p.kind is ActorKind.AI:
        keys = frozenset(
            k for k in keys if PERMISSIONS.get(k, Perm("ORG", "CRITICAL", False)).tier != "CRITICAL"
        )
    return keys


def _shape_error(p: Principal, perm: Perm | None, resource: Resource) -> str:
    if perm is None:
        return "unknown permission"
    if resource.org_id != p.org_id:
        return "other organisation"
    if perm.scope == "PROJECT" and resource.project_id is None:
        return "this permission needs a project"
    return ""


def decide(p: Principal, key: str, resource: Resource) -> Decision:
    """Decide one permission on one resource. Unknown keys are denied."""
    perm = PERMISSIONS.get(key)
    shape = _shape_error(p, perm, resource)
    if perm is None or shape:
        return Decision(False, key, shape or "unknown permission")
    outcome = evaluate(p.policies, p.role_ids, p.context)
    keys = _allowed_keys(p, resource, outcome)
    classes = frozenset(
        c for k in keys if (pm := PERMISSIONS.get(k)) is not None and (c := pm.field_class) is not None
    )
    if key not in keys:
        if outcome.effect in ("DENY_ACCESS", "DENY_SIGNIN", "READ_ONLY") and key in _keys(p, resource):
            return Decision(False, key, outcome.reason or "", policy_id=outcome.policy_id)
        return Decision(False, key, "you don't have this permission here")
    needs_aal2 = perm.tier == "CRITICAL" or outcome.effect == "STEP_UP"
    if needs_aal2 and p.context.aal != "aal2":
        why = outcome.reason if outcome.effect == "STEP_UP" else "needs multi-factor sign-in"
        return Decision(False, key, why or "", step_up=True, policy_id=outcome.policy_id)
    return Decision(True, key, field_classes=classes)


def require_decision(p: Principal, key: str, resource: Resource) -> Decision:
    """decide() or raise the problem the API returns (403 authz/denied or authz/step-up)."""
    d = decide(p, key, resource)
    if not d.allowed:
        kind = ProblemType.AUTHZ_STEP_UP if d.step_up else ProblemType.AUTHZ_DENIED
        raise ShasmiError(
            kind, "Not allowed" if not d.step_up else "Sign in again with your second factor", d.reason
        )
    return d
