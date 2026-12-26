"""Module facade (built in Sprint 3 T3).

The frozen contract BOQ, its rules (all per contract, from company defaults), variations, contract sums,
IPCs, and seams for price adjustment, subcontractor certificates and claims (wire models in `schemas`).
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE", "PLANNED_COMMANDS"]

FACADE = Facade(
    "Variations and interim payment certificates (IPC) after award.",
    (
        "contract.edit",
        "contract.lock",
        "measurement.record",
        "claim.manage",
        "variation.raise",
        "variation.approve",
        "ipc.prepare",
        "ipc.certify",
        "finance.read",
    ),
)
PLANNED_COMMANDS: tuple[str, ...] = ()
