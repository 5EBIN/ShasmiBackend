"""Tender revisions: snapshots, revision diff and addendum apply (boq_revisions, deltas).

Sprint 2 S0 fixed the contract (routes in shasmi.api.routes.boq answer 501); track S1 builds the commands.
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE", "PLANNED_COMMANDS"]

FACADE = Facade(
    "Tender revisions: snapshots, revision diff and addendum apply (boq_revisions, deltas).",
    ("estimate.prepare", "project.read"),
)
PLANNED_COMMANDS = ("revision.snapshot.create",)
