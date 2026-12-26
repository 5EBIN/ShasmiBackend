"""/v1/orgs/{org_id}/settings: company settings that are Sebin's calls (Sprint 3 T0, tracks T3 and T7).

contract-defaults: the rules a new contract starts from (retention, advance recovery, profit on
variations, indexation, claim notice periods), the FIDIC 2017 preset until the company sets its own;
notifications: which events send email (T7: approval requests and decisions and IPC certified, on
unless the company turns them off). Changing them needs
org.policies.manage (CRITICAL), like the company's other rules.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Body, Request
from fastapi.responses import JSONResponse

from shasmi.api.routes._http import (
    VERSIONED,
    VERSIONED_RESPONSES,
    On,
    dispatch,
    etag_from_body,
    if_match,
    router,
)
from shasmi.modules._settings import ContractDefaults, NotificationSettings
from shasmi.modules.notifications.settings import notifications_body
from shasmi.modules.post_contract import commands as post_contract
from shasmi.modules.post_contract.schemas import ContractRules
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller

MERGE = "application/merge-patch+json"
__all__ = ["routes"]

routes = router("settings", "org")
S = "/orgs/{org_id}/settings"
KEY = "org.policies.manage"


@routes.get(S + "/contract-defaults")
def get_contract_defaults(auth: Annotated[Authorized, require(KEY)]) -> ContractDefaults:
    """The company's default contract rules (the FIDIC 2017 preset, version 1, until it sets its own)."""
    return ContractDefaults.model_validate(post_contract.defaults_body(auth.uow))


@routes.patch(
    S + "/contract-defaults",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=ContractDefaults,
)
def patch_contract_defaults(
    request: Request,
    body: Annotated[ContractRules, Body(media_type=MERGE)],
    caller: Annotated[Caller, require(KEY, hold=False)],
) -> JSONResponse:
    """Set the company's default contract rules (existing contracts keep their own)."""
    on = On(None, {}, if_match(request), lambda b: b.get("version") if isinstance(b, dict) else None)
    return dispatch(request, caller, "org.contract_defaults.update", body, on)


@routes.get(S + "/notifications", response_model=NotificationSettings)
def get_notifications(auth: Annotated[Authorized, require(KEY)]) -> JSONResponse:
    """Which events send email (the ETag is the list's version, "1" before the company changes it)."""
    body, version = notifications_body(auth.uow)
    return JSONResponse(body, headers={"ETag": f'"{version}"', "Cache-Control": "no-store"})


@routes.put(
    S + "/notifications",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=NotificationSettings,
)
def set_notifications(
    body: NotificationSettings, request: Request, caller: Annotated[Caller, require(KEY, hold=False)]
) -> JSONResponse:
    """Replace the company's email list (events left out go back to their default)."""
    on = On(expected_version=if_match(request))
    return etag_from_body(dispatch(request, caller, "org.notifications.set", body, on))
