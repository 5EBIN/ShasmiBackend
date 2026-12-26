"""Module facade (built in Sprint 3 T9).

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
PLANNED_COMMANDS: tuple[str, ...] = ()
