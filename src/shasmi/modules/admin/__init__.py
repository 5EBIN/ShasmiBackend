"""Module facade, not built in Sprint 1 (see shasmi.modules.facade).

Org settings, members, roles and grants (on the platform authz admin API).
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE"]

FACADE = Facade("Org settings, members, roles and grants (on the platform authz admin API).", ())
