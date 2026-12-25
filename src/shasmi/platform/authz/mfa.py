"""Company MFA rules: who must sign in with a second factor, decided per request (migration 0014).

A rule targets the company, a branch, a role or one person and says Off, Allowed or Required, with
grace days for new members to enrol. The most specific rule wins (person > role > branch > company; a
deeper branch beats its parent); on a tie the strictest wins. With no rule, org_settings.mfa_required
decides (Required, else Allowed). An exception excuses one person for a set time (<= 30 days).

The floor: Owners, Admins and anyone holding an approval key need MFA whatever the rules or exceptions
say (Google Workspace 2SV enforcement: per group/OU, enrolment period, temporary exception; but admin
accounts are never exempt). Admin and approval changes also need a proof in the last 15 minutes (auth
audit item 10). No DB, clock or framework; callers pass `now`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.authz.catalogue import APPROVAL_KEYS
from shasmi.platform.authz.grants import Grant, unit_contains

__all__ = [
    "AVAILABLE_FACTORS",
    "DEFAULT_GRACE_DAYS",
    "FACTOR_TYPES",
    "FLOOR_TIERS",
    "MAX_EXCEPTION_DAYS",
    "MAX_STEP_UP_MINUTES",
    "MIN_STEP_UP_MINUTES",
    "RECENT_PROOF",
    "MfaException",
    "MfaOrg",
    "MfaRequirement",
    "MfaRule",
    "MfaSubject",
    "Setting",
    "TargetKind",
    "check_factors",
    "is_floor",
    "proof_is_recent",
    "resolve",
    "subject_from_grants",
]

Setting = Literal["OFF", "ALLOWED", "REQUIRED"]
TargetKind = Literal["ORG", "UNIT", "ROLE", "USER"]
FactorType = Literal["totp", "phone", "webauthn"]
FACTOR_TYPES: tuple[FactorType, ...] = ("totp", "phone", "webauthn")
AVAILABLE_FACTORS: frozenset[str] = frozenset(
    {"totp"}
)  # phone and webauthn are seams (Supabase: SMS cost, no passkeys)
FLOOR_TIERS = frozenset({"OWNER", "ADMIN"})
DEFAULT_GRACE_DAYS = 7
MAX_EXCEPTION_DAYS = 30
RECENT_PROOF = timedelta(minutes=15)  # default re-check window; companies pick 5..60 minutes
MIN_STEP_UP_MINUTES, MAX_STEP_UP_MINUTES = 5, 60
_STRICT: dict[str, int] = {"OFF": 0, "ALLOWED": 1, "REQUIRED": 2}
_LEVEL: dict[str, int] = {"ORG": 0, "UNIT": 1, "ROLE": 2, "USER": 3}


@dataclass(frozen=True, slots=True)
class MfaRule:
    """One mfa_policies row."""

    id: UUID
    target_kind: TargetKind
    target_id: UUID
    setting: Setting
    grace_days: int = DEFAULT_GRACE_DAYS
    unit_path: str | None = None  # UNIT rules: the branch's path


@dataclass(frozen=True, slots=True)
class MfaException:
    """One live mfa_exceptions row."""

    id: UUID
    user_id: UUID
    expires_at: datetime
    reason: str


@dataclass(frozen=True, slots=True)
class MfaSubject:
    """What the rules look at about one person in one company."""

    user_id: UUID
    tier: str | None
    role_ids: frozenset[UUID]
    unit_paths: frozenset[str]  # branches they hold a role in (a project role counts for its branch)
    approver: bool
    joined_at: datetime | None


@dataclass(frozen=True, slots=True)
class MfaRequirement:
    """The resolved rule for one person. `enforced(now)` says whether aal2 is needed right now."""

    setting: Setting
    source: Literal["floor", "USER", "ROLE", "UNIT", "ORG", "default"]
    floor: bool
    rule_id: UUID | None = None
    grace_until: datetime | None = None
    exception_id: UUID | None = None
    exception_until: datetime | None = None
    step_up_window: timedelta = timedelta(minutes=15)  # org_settings.step_up_minutes (5..60)

    def enforced(self, now: datetime) -> bool:
        """Required, the enrolment grace is over and no exception is live."""
        if self.setting != "REQUIRED":
            return False
        if self.exception_until is not None and now < self.exception_until:
            return False
        return self.grace_until is None or now >= self.grace_until


def is_floor(s: MfaSubject) -> bool:
    """Owners, Admins and approvers always need MFA."""
    return s.tier in FLOOR_TIERS or s.approver


def subject_from_grants(
    user_id: UUID, tier: str | None, grants: Iterable[Grant], joined_at: datetime | None
) -> MfaSubject:
    """Build the subject from the person's loaded grants (delegations of approval keys count too)."""
    gs = tuple(grants)
    return MfaSubject(
        user_id=user_id,
        tier=tier,
        role_ids=frozenset(g.role_id for g in gs if g.role_id is not None),
        unit_paths=frozenset(g.unit_path for g in gs if g.unit_path),
        approver=any(g.permissions & APPROVAL_KEYS for g in gs),
        joined_at=joined_at,
    )


def _rank(rule: MfaRule, s: MfaSubject, org_id: UUID) -> tuple[int, int] | None:
    """How specific a matching rule is, or None when it doesn't target this person."""
    if rule.target_kind == "USER":
        return (3, 0) if rule.target_id == s.user_id else None
    if rule.target_kind == "ROLE":
        return (2, 0) if rule.target_id in s.role_ids else None
    if rule.target_kind == "UNIT":
        path = rule.unit_path
        if path is None or not any(unit_contains(path, p) for p in s.unit_paths):
            return None
        return (1, path.count(".") + 1)
    return (0, 0) if rule.target_id == org_id else None


@dataclass(frozen=True, slots=True)
class MfaOrg:
    """The company's MFA settings: its id, the default switch and the re-check window."""

    org_id: UUID
    required: bool = False  # org_settings.mfa_required: the default with no rule
    step_up_minutes: int = 15


def resolve(
    rules: Iterable[MfaRule], exceptions: Iterable[MfaException], s: MfaSubject, org: MfaOrg
) -> MfaRequirement:
    """The rule that applies to this person, the floor on top, then any exception."""
    best: tuple[tuple[int, int], MfaRule] | None = None
    for r in rules:
        rank = _rank(r, s, org.org_id)
        if rank is None:
            continue
        if (
            best is None
            or rank > best[0]
            or (rank == best[0] and _STRICT[r.setting] > _STRICT[best[1].setting])
        ):
            best = (rank, r)
    rule = best[1] if best else None
    setting: Setting = rule.setting if rule else ("REQUIRED" if org.required else "ALLOWED")
    source: Literal["floor", "USER", "ROLE", "UNIT", "ORG", "default"] = (
        rule.target_kind if rule else "default"
    )
    floor = is_floor(s)
    if floor and setting != "REQUIRED":
        setting, source = "REQUIRED", "floor"
    grace_days = rule.grace_days if rule else DEFAULT_GRACE_DAYS
    grace_until = s.joined_at + timedelta(days=grace_days) if s.joined_at else None
    live = [e for e in exceptions if e.user_id == s.user_id]
    exc = None if floor or not live else max(live, key=lambda e: e.expires_at)
    return MfaRequirement(
        setting=setting,
        source=source,
        floor=floor,
        rule_id=rule.id if rule else None,
        grace_until=grace_until,
        exception_id=exc.id if exc else None,
        exception_until=exc.expires_at if exc else None,
        step_up_window=timedelta(
            minutes=min(MAX_STEP_UP_MINUTES, max(MIN_STEP_UP_MINUTES, org.step_up_minutes))
        ),
    )


def proof_is_recent(
    factor_verified_at: datetime | None, now: datetime, window: timedelta = RECENT_PROOF
) -> bool:
    """A second-factor code inside the window (never from a clock ahead of ours). A password or SSO
    sign-in alone never counts (Sebin, Dec 25: "require the code too")."""
    return factor_verified_at is not None and timedelta(0) <= now - factor_verified_at <= window


def check_factors(factors: Iterable[str]) -> None:
    """Only factor types that ship can be allowed (TOTP now; SMS and passkeys are seams)."""
    chosen = set(factors)
    if not chosen:
        raise ShasmiError(ProblemType.VALIDATION, "Keep at least one sign-in factor")
    off = sorted(chosen - AVAILABLE_FACTORS)
    if off:
        raise ShasmiError(ProblemType.VALIDATION, "This sign-in factor isn't available yet", ", ".join(off))
