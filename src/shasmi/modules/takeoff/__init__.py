"""Module facade (Sprint 3 T4).

Drawing sheets with scaled viewports, measurements linked to BOQ items, the revision overlay, the live
legend, and the DWG and BIM seam (wire models in `schemas`).
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE", "PLANNED_COMMANDS"]

FACADE = Facade(
    "Quantity takeoff from drawings into BOQ quantities.",
    (
        "takeoff.edit",
        "boq.qty.edit",
    ),
)
PLANNED_COMMANDS: tuple[str, ...] = ()  # all built in Sprint 3 T4
