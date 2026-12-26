"""Module facade (Sprint 3 T0: contract only; track T2 builds it).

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
PLANNED_COMMANDS: tuple[str, ...] = (
    "package.create",
    "package.update",
    "package.items.set",
    "package.alternate.create",
    "quote.create",
    "quote.update",
    "quote.line.update",
    "award.recommend",
    "award.approve",
    "package.invite",
    "quote.submit",
    "vendor.create",
    "vendor.update",
)
