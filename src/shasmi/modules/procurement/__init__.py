"""Module facade, not built in Sprint 1 (see shasmi.modules.facade).

Packages, invitations, quotes, bid leveling and awards.
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE"]

FACADE = Facade(
    "Packages, invitations, quotes, bid leveling and awards.",
    (
        "quote.submit",
        "award.recommend",
        "award.approve",
    ),
)
