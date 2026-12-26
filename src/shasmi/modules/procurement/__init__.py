"""Module facade (Sprint 3 T2 built it; the bidder portal is still a seam).

Packages with alternates, quotes normalised and levelled with plugs, soft and final award into a subcontract
or purchase order, the company directory, and the outside bidder portal seam (wire models in `schemas`).
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE", "PLANNED_COMMANDS"]

FACADE = Facade(
    "Packages, invitations, quotes, bid leveling and awards.",
    (
        "procurement.edit",
        "vendor.manage",
        "quote.submit",
        "award.recommend",
        "award.approve",
    ),
)
# Built in Sprint 3 T2 (commands.py); the outside bidder portal stays a seam until its sign-in exists.
PLANNED_COMMANDS: tuple[str, ...] = ("package.invite", "quote.submit")
