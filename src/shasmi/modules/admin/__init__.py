"""Company admin area: members, roles, branches, grants, access rules, devices, support, limits.

Built on the platform authz model (shasmi.platform.authz); commands in `commands`, read models in `review`,
role templates in `templates`, wire models in `schemas`.
"""

from __future__ import annotations

from shasmi.modules.facade import Facade

__all__ = ["FACADE"]

FACADE = Facade(
    "Org settings, members, roles and grants (on the platform authz admin API).",
    ("org.members.manage", "org.roles.manage", "org.units.manage", "org.policies.manage", "org.sso.manage",
     "support.grant", "org.billing", "org.audit.read", "project.move", "project.members.manage"),
)  # fmt: skip
