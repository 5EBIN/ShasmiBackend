"""Offline grace for desktop-lite (auth AU-07, AT-8; design doc: device-key grace, not a cached token).

The cloud signs `grace_until` at each online check (last online + org offline_grace_days, at most 14).
Offline, the device keeps `last_seen_max`, the latest time it has ever seen (wall clock or cloud);
a clock moved back past it beyond a small tolerance locks the data (clock_rollback), and past
`grace_until` the user must sign in online again. A revoked device is locked on reconnect.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from shasmi.core.problems import ProblemType, ShasmiError

__all__ = ["MAX_GRACE_DAYS", "GraceState", "check_offline", "grace_until"]

MAX_GRACE_DAYS = 14
ROLLBACK_TOLERANCE = timedelta(minutes=5)  # NTP corrections and DST are not rollbacks


@dataclass(frozen=True, slots=True)
class GraceState:
    """What the device stores beside its signed grace token."""

    grace_until: datetime
    last_seen_max: datetime
    revoked: bool = False


def grace_until(last_online: datetime, offline_grace_days: int) -> datetime:
    """End of the offline window the cloud signs (0 days = no offline use)."""
    days = max(0, min(offline_grace_days, MAX_GRACE_DAYS))
    return last_online + timedelta(days=days)


def check_offline(state: GraceState, now: datetime) -> GraceState:
    """Allow offline use or raise; returns the state with last_seen_max moved forward."""
    if state.revoked:
        raise ShasmiError(ProblemType.AUTHN_REQUIRED, "This device was signed out", "local data is locked")
    if now < state.last_seen_max - ROLLBACK_TOLERANCE:
        raise ShasmiError(ProblemType.AUTHN_REQUIRED, "The computer's clock moved back", "sign in online")
    if max(now, state.last_seen_max) >= state.grace_until:
        raise ShasmiError(ProblemType.AUTHN_REQUIRED, "Offline time is up", "sign in online to continue")
    return replace(state, last_seen_max=max(now, state.last_seen_max))
