"""Module facade (Sprint 3 T0: contract only; track T4 builds it).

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
PLANNED_COMMANDS: tuple[str, ...] = (
    "takeoff.drawing.upload",
    "takeoff.sheet.update",
    "takeoff.sheet.revise",
    "takeoff.measurement.create",
    "takeoff.measurement.update",
    "takeoff.measurement.delete",
    "takeoff.quantities.apply",
    "takeoff.export",
    "takeoff.toolsets.set",
    "takeoff.model.upload",
)
