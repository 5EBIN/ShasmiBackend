"""Context rules (ABAC). Policies only take rights away, and deny wins (RBAC design section 6).

Evaluated in Python on every request, because the IP, device, MFA level and time can change in the
middle of a session. The client IP must come from the trusted proxy's hop only (see platform.http).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, time
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from typing import Literal
from uuid import UUID

__all__ = ["AccessContext", "Effect", "Outcome", "Policy", "evaluate"]

Effect = Literal["DENY_SIGNIN", "DENY_ACCESS", "READ_ONLY", "STEP_UP"]
_RANK: dict[Effect, int] = {"STEP_UP": 1, "READ_ONLY": 2, "DENY_ACCESS": 3, "DENY_SIGNIN": 4}


@dataclass(frozen=True, slots=True)
class AccessContext:
    """Facts about this request that context rules look at."""

    client_ip: IPv4Address | IPv6Address | None
    aal: str  # "aal1" | "aal2"
    device_registered: bool
    offline: bool
    local_time: datetime  # now in the org's time zone
    audience: Literal["INTERNAL", "EXTERNAL"] = "INTERNAL"
    signing_in: bool = False
    factor_verified_at: datetime | None = None  # last second-factor code (session amr), for the recent check
    mfa_trusted: bool = False  # signed in on a device trusted for the company MFA rule (not for admin)


@dataclass(frozen=True, slots=True)
class Policy:
    """One access_policies row."""

    id: UUID
    name: str
    effect: Effect
    applies_role_id: UUID | None = None
    applies_audience: Literal["INTERNAL", "EXTERNAL"] | None = None
    allowed_cidrs: tuple[IPv4Network | IPv6Network, ...] = ()
    require_registered_device: bool = False
    require_aal2: bool = False
    allowed_days: tuple[int, ...] = ()  # ISO weekday 1 = Monday .. 7 = Sunday
    allowed_from: time | None = None
    allowed_to: time | None = None
    allow_offline: bool = True
    enabled: bool = True

    def applies(self, role_ids: frozenset[UUID], audience: str) -> bool:
        """Whether the policy targets this actor."""
        if not self.enabled:
            return False
        if self.applies_role_id is not None and self.applies_role_id not in role_ids:
            return False
        return self.applies_audience is None or self.applies_audience == audience

    def broken_by(self, ctx: AccessContext) -> str | None:
        """The first condition this request fails, or None."""
        ip = ctx.client_ip
        checks = (
            (
                bool(self.allowed_cidrs) and (ip is None or not any(ip in n for n in self.allowed_cidrs)),
                "outside the allowed network",
            ),
            (self.require_registered_device and not ctx.device_registered, "not on a registered device"),
            (self.require_aal2 and ctx.aal != "aal2", "needs multi-factor sign-in"),
            (
                bool(self.allowed_days) and ctx.local_time.isoweekday() not in self.allowed_days,
                "outside allowed days",
            ),
            (not self._in_hours(ctx.local_time.time().replace(tzinfo=None)), "outside allowed hours"),
            (ctx.offline and not self.allow_offline, "offline use is off"),
        )
        return next((why for broken, why in checks if broken), None)

    def _in_hours(self, now: time) -> bool:
        start, end = self.allowed_from, self.allowed_to
        if start is None or end is None:
            return True
        return start <= now < end if start <= end else (now >= start or now < end)  # overnight window


@dataclass(frozen=True, slots=True)
class Outcome:
    """The strongest effect among broken policies, with the rule that caused it."""

    effect: Effect | None
    policy_id: UUID | None = None
    reason: str | None = None


def evaluate(policies: Iterable[Policy], role_ids: frozenset[UUID], ctx: AccessContext) -> Outcome:
    """Apply every policy; the strongest broken one wins (DENY_SIGNIN > DENY_ACCESS > READ_ONLY > STEP_UP)."""
    best = Outcome(None)
    for p in policies:
        if not p.applies(role_ids, ctx.audience):
            continue
        why = p.broken_by(ctx)
        if why is None:
            continue
        effect: Effect = p.effect
        if effect == "DENY_SIGNIN" and not ctx.signing_in:
            effect = "DENY_ACCESS"  # a sign-in rule broken mid-session (IP changed) still ends access
        if best.effect is None or _RANK[effect] > _RANK[best.effect]:
            best = Outcome(effect, p.id, f"{p.name}: {why}")
    return best
