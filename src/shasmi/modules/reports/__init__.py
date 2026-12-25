"""Printed and exported reports (tender summary, bills, comparisons) and spreadsheet import.

Sprint 2 S0 fixed the contract; track S3 built it: commands (reports.commands), jobs (reports.jobs),
the printed report and its reconciliation (reports.build), the spreadsheet reader (reports.importing).
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE", "PLANNED_COMMANDS"]

FACADE = Facade(
    "Printed and exported reports (tender summary, bills, comparisons) and spreadsheet import.",
    ("project.read", "boq.structure.edit"),
)
PLANNED_COMMANDS: tuple[str, ...] = ()  # all built in Sprint 2 S3
