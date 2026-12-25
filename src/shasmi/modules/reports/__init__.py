"""Module facade, not built in Sprint 1 (see shasmi.modules.facade).

Printed and exported reports (tender summary, bills, comparisons).
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE"]

FACADE = Facade("Printed and exported reports (tender summary, bills, comparisons).", ())
