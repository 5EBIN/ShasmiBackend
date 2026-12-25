"""Module facade, not built in Sprint 1 (see shasmi.modules.facade).

Variations and interim payment certificates (IPC) after award.
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE"]

FACADE = Facade(
    "Variations and interim payment certificates (IPC) after award.",
    (
        "variation.raise",
        "variation.approve",
        "ipc.prepare",
        "ipc.certify",
    ),
)
