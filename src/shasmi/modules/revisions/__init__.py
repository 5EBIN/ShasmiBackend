"""Tender revisions: snapshots and revision diff (commands in `commands`); addendum apply comes later.

Sprint 2 S0 fixed the contract; track S1 built the snapshot, list, read and diff (boq_revisions, snapshots,
snapshot_lines).
Sprint 3 T0 added the contract for alternative estimates and the deep compare (revisions.options); track T1
built them (revisions.alternatives, revisions.compare).
"""

from __future__ import annotations

__all__ = ["PLANNED_COMMANDS"]

PLANNED_COMMANDS: tuple[str, ...] = ()  # Sprint 3 T1 built the T0 commands
