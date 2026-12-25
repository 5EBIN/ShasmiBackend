"""Printed and exported reports (tender summary, bills, comparisons) and spreadsheet import.

Sprint 2 S0 fixed the contract (routes in shasmi.api.routes.reports answer 501); track S3 builds them.
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE", "PLANNED_COMMANDS"]

FACADE = Facade(
    "Printed and exported reports (tender summary, bills, comparisons) and spreadsheet import.",
    ("project.read", "boq.structure.edit"),
)
PLANNED_COMMANDS = ("report.export.request", "report.print.request", "boq.import.parse", "boq.import.apply")
