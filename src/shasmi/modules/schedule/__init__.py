"""Module facade (Sprint 3 T0: contract only; track T9 builds it).

Monthly cash flow and the S-curve from the IPC plan, and the earned value seam (wire models in `schemas`).
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE", "PLANNED_COMMANDS"]

FACADE = Facade(
    "Programme and cash flow from the priced BOQ.",
    (
        "cashflow.edit",
        "finance.read",
    ),
)
PLANNED_COMMANDS: tuple[str, ...] = (
    "cashflow.settings.update",
    "cashflow.plan.set",
)
