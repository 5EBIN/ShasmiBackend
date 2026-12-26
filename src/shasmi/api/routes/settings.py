"""/v1/orgs/{org_id}/settings: company settings that are Sebin's calls (Sprint 3 T0, tracks T3 and T7).

contract-defaults: the rules a new contract starts from (retention, advance recovery, profit on
variations, indexation, claim notice periods); notifications: which events send email. Both start
empty: no value is preset and no event sends email until the company chooses. Changing them needs
org.policies.manage (CRITICAL), like the company's other rules.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Body
from fastapi.responses import JSONResponse

from shasmi.api.routes._http import VERSIONED, VERSIONED_RESPONSES, not_built, router, stub
from shasmi.modules._settings import ContractDefaults, NotificationSettings
from shasmi.modules.post_contract.schemas import ContractRules
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

MERGE = "application/merge-patch+json"
__all__ = ["routes"]

routes = router("settings", "org")
S = "/orgs/{org_id}/settings"
KEY = "org.policies.manage"


@routes.get(S + "/contract-defaults", openapi_extra=stub("T3"))
def get_contract_defaults(auth: Annotated[Authorized, require(KEY)]) -> ContractDefaults:
    """The company's default contract rules (every value null until set)."""
    not_built("contract defaults read", "T3")


@routes.patch(
    S + "/contract-defaults",
    openapi_extra=stub("T3", VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=ContractDefaults,
)
def patch_contract_defaults(
    body: Annotated[ContractRules, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(KEY, hold=False)],
) -> JSONResponse:
    """Set the company's default contract rules (existing contracts keep their own)."""
    not_built("org.contract_defaults.update", "T3")


@routes.get(S + "/notifications", openapi_extra=stub("T7"))
def get_notifications(auth: Annotated[Authorized, require(KEY)]) -> NotificationSettings:
    """Which events send email (none until the company picks)."""
    not_built("notification settings read", "T7")


@routes.put(
    S + "/notifications",
    openapi_extra=stub("T7", VERSIONED),
    responses=VERSIONED_RESPONSES,
    response_model=NotificationSettings,
)
def set_notifications(
    body: NotificationSettings, caller: Annotated[Caller, require(KEY, hold=False)]
) -> JSONResponse:
    """Replace the company's email list."""
    not_built("org.notifications.set", "T7")
