"""/v1/me/orgs: which organisation a signed-in person works in, before any org is in the URL.

Resolution, in order (Sebin's decision: all three, by the org's tier):
  1. subdomain: the Host's first label is the slug of one of the caller's orgs whose tier gives it an
     address (SUBDOMAIN or DEDICATED);
  2. single: the caller has exactly one active membership (single-membership orgs guarantee this);
  3. otherwise none is resolved and the app shows a picker of `orgs`.
The list comes from shasmi_priv.my_orgs(), which returns only the caller's own memberships, so a forged
Host can only choose among orgs the caller already belongs to.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, Request, Response
from pydantic import Field

from shasmi.adapters.db import org_repo
from shasmi.api.routes._http import router
from shasmi.api.routes.session import live_session
from shasmi.api.types import StrictModel
from shasmi.platform.authz import public_route
from shasmi.platform.db.tenancy import bind_tenant
from shasmi.platform.sessions import SessionInfo

__all__ = ["MyOrgs", "routes"]

routes = router("session", "none")

ADDRESSED = frozenset({"SUBDOMAIN", "DEDICATED"})


class MyOrg(StrictModel):
    org_id: UUID
    name: str
    slug: str | None = None
    tier: Literal["SHARED", "SUBDOMAIN", "DEDICATED"]
    org_role: Literal["OWNER", "ADMIN", "BILLING", "MEMBER", "EXTERNAL"]


class MyOrgs(StrictModel):
    """Your organisations, and the one to open (null: show a picker)."""

    orgs: Annotated[list[MyOrg], Field(max_length=500)]
    resolved_org_id: UUID | None = None
    resolved_by: Literal["subdomain", "single"] | None = None


def resolve(orgs: list[MyOrg], host: str) -> tuple[UUID | None, str | None]:
    """The org to open from the request's host and the caller's memberships."""
    labels = host.split(":", 1)[0].lower().split(".")
    if len(labels) >= 3:
        for o in orgs:
            if o.tier in ADDRESSED and o.slug == labels[0]:
                return o.org_id, "subdomain"
    if len(orgs) == 1:
        return orgs[0].org_id, "single"
    return None, None


@routes.get("/me/orgs")
@public_route("the caller's own memberships only (shasmi_priv.my_orgs); the cookie is checked in the handler")
def my_orgs(
    request: Request, response: Response, info: Annotated[SessionInfo, Depends(live_session)]
) -> MyOrgs:
    """Your active organisations and which one this address opens."""
    with request.app.state.platform.runtime.sessions() as s, s.begin():
        bind_tenant(s, org_id=None, user_id=info.user_id)
        orgs = [MyOrg.model_validate(r) for r in org_repo.my_orgs(s)]
    org, how = resolve(orgs, request.headers.get("host", ""))
    response.headers["Cache-Control"] = "no-store"
    return MyOrgs(orgs=orgs, resolved_org_id=org, resolved_by=how)
