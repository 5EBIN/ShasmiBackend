"""Permission catalogue: the one list of permission keys, matching the seed in migration 0001.

Rules (checked by tools/gates/rbac_gate.py): every key has scope, tier and external_ok; keys ending in
approve, certify, lock, award or open are CRITICAL; CRITICAL keys are never external_ok.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

__all__ = ["PERMISSIONS", "Perm"]


@dataclass(frozen=True, slots=True)
class Perm:
    """One permission key's metadata."""

    scope: Literal["ORG", "PROJECT"]
    tier: Literal["LOW", "HIGH", "CRITICAL"]
    external_ok: bool
    module: str = ""
    field_class: str | None = None


PERMISSIONS = {  # plain assignment: the RBAC gate reads it with ast
    "ipc.prepare": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="post_contract"),
    "ipc.certify": Perm(scope="PROJECT", tier="CRITICAL", external_ok=False, module="post_contract"),
    "library.rate.propose": Perm(scope="ORG", tier="LOW", external_ok=False, module="library"),
    "library.rate.approve": Perm(scope="ORG", tier="CRITICAL", external_ok=False, module="library"),
    "award.recommend": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="procurement"),
    "award.approve": Perm(scope="PROJECT", tier="CRITICAL", external_ok=False, module="procurement"),
    "variation.raise": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="post_contract"),
    "variation.approve": Perm(scope="PROJECT", tier="CRITICAL", external_ok=False, module="post_contract"),
    "quote.submit": Perm(scope="PROJECT", tier="LOW", external_ok=True, module="procurement"),
    "cost.net.read": Perm(
        scope="PROJECT", tier="HIGH", external_ok=False, module="boq", field_class="NET_COST"
    ),
    "margin.read": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="boq", field_class="MARGIN"),
    # 0007: Sprint 1 modules (RBAC design section 4). BOQ keys are checked on the bill (BILL grants work).
    "project.read": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="project"),
    "project.create": Perm(scope="ORG", tier="LOW", external_ok=False, module="project"),
    "project.edit": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="project"),
    "project.archive": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="project"),
    "boq.structure.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="boq"),
    "boq.qty.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="boq"),
    "boq.rate.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="boq"),
    "ra.edit": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="boq"),
    "markup.edit": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="boq"),
    "estimate.prepare": Perm(scope="PROJECT", tier="HIGH", external_ok=False, module="boq"),
    "estimate.lock": Perm(scope="PROJECT", tier="CRITICAL", external_ok=False, module="boq"),
    "sync.checkout": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="sync"),
    "suggestion.accept": Perm(scope="PROJECT", tier="LOW", external_ok=False, module="ml"),
}
