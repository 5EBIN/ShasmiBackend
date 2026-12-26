"""Role templates from the RBAC design matrix (section 5), as starting points for custom roles.

A template is not a role: creating a role from one makes an ordinary custom role the company can edit.
Keys that aren't in the catalogue yet (procurement, IPC and report keys of later sprints) are left out,
so every template validates today and grows as modules land.
"""

from __future__ import annotations

from dataclasses import dataclass

from shasmi.platform.authz.catalogue import PERMISSIONS

__all__ = ["TEMPLATES", "Template"]

_BOQ = ("boq.structure.edit", "boq.qty.edit", "boq.rate.edit", "ra.edit")
_SEE_COST = ("project.read", "cost.net.read", "margin.read")
_LIB = "library.read"  # internal estimating roles price from the company library (0020)
_PRICE = (*_SEE_COST, _LIB)


@dataclass(frozen=True, slots=True)
class Template:
    """One role template."""

    key: str
    name: str
    usual_scopes: tuple[str, ...]
    keys: tuple[str, ...]
    audience: str = "INTERNAL"

    @property
    def permissions(self) -> tuple[str, ...]:
        """The template's keys that exist in the catalogue now, with the takeoff defaults (0027): internal
        roles that edit quantities measure (takeoff.edit), internal roles that read projects see takeoff
        (takeoff.read); external roles get neither."""
        keys = set(self.keys)
        if self.audience == "INTERNAL":
            keys |= {"takeoff.edit"} if "boq.qty.edit" in keys else set()
            keys |= {"takeoff.read"} if "project.read" in keys else set()
        return tuple(sorted(k for k in keys if k in PERMISSIONS))


TEMPLATES: tuple[Template, ...] = (
    Template(
        "DIRECTOR",
        "Director",
        ("ORG", "UNIT"),
        (
            *_SEE_COST,
            _LIB,
            "estimate.lock",
            "award.approve",
            "variation.approve",
            "ipc.certify",
            "org.audit.read",
        ),
    ),
    Template(
        "COMMERCIAL_MANAGER",
        "Commercial Manager",
        ("ORG", "UNIT", "PROJECT"),
        (
            *_SEE_COST,
            _LIB,
            "markup.edit",
            "estimate.lock",
            "award.approve",
            "variation.approve",
            "ipc.certify",
        ),
    ),
    Template(
        "ESTIMATION_MANAGER",
        "Estimation Manager / Senior Estimator",
        ("UNIT", "PROJECT"),
        (
            *_SEE_COST,
            *_BOQ,
            _LIB,
            "project.create",
            "project.edit",
            "markup.edit",
            "estimate.lock",
            "library.rate.approve",
            "project.move",
        ),
    ),
    Template(
        "ESTIMATOR",
        "Estimator",
        ("PROJECT",),
        (
            *_SEE_COST,
            *_BOQ,
            _LIB,
            "estimate.prepare",
            "library.rate.propose",
            "suggestion.accept",
            "sync.checkout",
        ),
    ),
    Template(
        "QS", "Quantity Surveyor", ("PROJECT",), ("project.read", "boq.qty.edit", _LIB, "sync.checkout")
    ),
    Template(
        "PROCUREMENT", "Procurement", ("PROJECT",), ("project.read", "cost.net.read", _LIB, "award.recommend")
    ),
    Template("PLANNER", "Planner", ("PROJECT",), _SEE_COST),
    Template("SITE_QS", "Site QS / PM", ("PROJECT",), (*_SEE_COST, "variation.raise", "ipc.prepare")),
    Template("VIEWER", "Viewer", ("ORG", "PROJECT"), ("project.read",)),
    # Sebin, Dec 25: three roles the role-model check found missing.
    Template(
        "PROJECT_ADMIN", "Project Administrator", ("PROJECT",), ("project.read", "project.members.manage")
    ),
    Template(
        "FINANCE",
        "Finance / Accounts",
        ("ORG", "UNIT", "PROJECT"),
        ("project.read", "finance.read", "payment.record"),
    ),
    Template(
        "DOCUMENT_CONTROLLER", "Document Controller", ("PROJECT",), ("project.read", "tender.docs.issue")
    ),
    Template("SUBCONTRACTOR", "Subcontractor", ("PACKAGE",), ("quote.submit",), "EXTERNAL"),
)
