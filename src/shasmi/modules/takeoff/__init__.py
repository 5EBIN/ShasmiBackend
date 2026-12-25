"""Module facade, not built in Sprint 1 (see shasmi.modules.facade).

Quantity takeoff from drawings into BOQ quantities.
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE"]

FACADE = Facade("Quantity takeoff from drawings into BOQ quantities.", ())
