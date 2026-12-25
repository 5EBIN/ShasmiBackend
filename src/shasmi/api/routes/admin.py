"""/v1/orgs/{org_id}/admin: the company admin area, plus /me/capabilities and project members.

Reads check the area's key and read in one transaction; writes are bus commands (modules.admin.commands)
that check again inside their own transaction. Admin keys are CRITICAL (MFA sign-in) except
org.audit.read. Owners and Admins hold them through their org tier (platform.authz.tiers).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Body, Query, Request
from fastapi.responses import JSONResponse

from shasmi.adapters.db import admin_repo, mfa_repo
from shasmi.api.routes._http import (
    IDEMPOTENT,
    VERSIONED,
    VERSIONED_RESPONSES,
    Cursor,
    Limit,
    Member,
    On,
    dispatch,
    if_match,
    next_cursor,
    offset_of,
    project_of,
    router,
)
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules.admin import schemas as w
from shasmi.modules.admin.commands import TIER_ONLY_KEYS, ProjectGrant, SupportCommand, grantable_roles
from shasmi.modules.admin.mfa import status_for, status_out
from shasmi.modules.admin.review import PLAN_FEATURES, access_review, capabilities, preview
from shasmi.modules.admin.templates import TEMPLATES
from shasmi.platform.audit import AuditEntry
from shasmi.platform.authz import public_route
from shasmi.platform.authz.admin import SOD_PAIRS
from shasmi.platform.authz.catalogue import PERMISSIONS
from shasmi.platform.authz.grants import Resource
from shasmi.platform.http import Authorized, require
from shasmi.platform.uow import Caller, UnitOfWork, transaction

__all__ = ["me", "projects", "routes"]

routes = router("admin")
projects = router("admin", "project")
me = router("me")
A = "/orgs/{org_id}/admin"
P = "/orgs/{org_id}/projects/{project_id}"
MERGE = "application/merge-patch+json"
Include = Annotated[bool, Query()]


def _ver(body: Any) -> Any:
    return body.get("version")


def _page[M](model: type[M], rows: list[dict[str, Any]], offset: int, limit: int) -> M:
    items = rows[offset : offset + limit]
    return model.model_validate(  # type: ignore[attr-defined, no-any-return]
        {"items": items, "next_cursor": next_cursor(offset, limit, len(items))}
    )


def _sql_page[M](model: type[M], rows: list[dict[str, Any]], offset: int, limit: int) -> M:
    return model.model_validate(  # type: ignore[attr-defined, no-any-return]
        {"items": rows, "next_cursor": next_cursor(offset, limit, len(rows))}
    )


def _s(auth: Authorized) -> tuple[UnitOfWork, UUID]:
    return auth.uow, auth.uow.caller.org_id


# ---- me -------------------------------------------------------------------------------------------
@me.get("/orgs/{org_id}/me/capabilities")
@public_route("the caller's own effective keys; the unit of work checks active membership first")
def my_capabilities(
    uow: Member, project_id: Annotated[UUID | None, Query(description="Keys on this project")] = None
) -> w.Capabilities:
    """Your keys here after access rules, keys waiting for an MFA sign-in, and keys a rule took away
    (with the reason to show, like "Office network only: outside the allowed network")."""
    resource = uow.project(project_id) if project_id else Resource(uow.caller.org_id)
    return w.Capabilities.model_validate(capabilities(uow, resource))


@me.get("/orgs/{org_id}/me/mfa")
@public_route("the caller's own MFA rule; the unit of work checks active membership first")
def my_mfa(uow: Member) -> w.MfaStatus:
    """What the company's MFA rules ask of you now: Required, Allowed or Off, why, the enrolment grace
    and whether this session has a second factor (aal2) proven in the last 15 minutes."""
    req = uow.mfa()
    if req is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return status_out(uow, uow.caller.user_id, req, own=True)


@me.get("/orgs/{org_id}/me/support-access")
@public_route("whether support is in the caller's own company now; the unit of work checks membership first")
def my_support_access(uow: Member) -> w.SupportAccess:
    """For the banner every member sees: Shasmi support can come in now, why, and until when."""
    row = admin_repo.support_live(uow.session, uow.caller.org_id)
    return w.SupportAccess(active=False) if row is None else w.SupportAccess(active=True, **row)


# ---- members and invitations ----------------------------------------------------------------------
@routes.get(A + "/members")
def list_members(
    auth: Annotated[Authorized, require("org.members.manage")],
    limit: Limit = 50,
    cursor: Cursor = None,
    status: Annotated[Literal["INVITED", "ACTIVE", "SUSPENDED"] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=80)] = None,
) -> w.MemberList:
    """Members with their tier and number of live grants."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    rows = admin_repo.member_list(
        uow.session, org, {"status": status, "q": q, "limit": limit, "offset": offset}
    )
    return _sql_page(w.MemberList, rows, offset, limit)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(A + "/members/{user_id}/suspend", openapi_extra=IDEMPOTENT, response_model=w.MemberChanged)
def suspend_member(
    user_id: UUID, request: Request, caller: Annotated[Caller, require("org.members.manage", hold=False)]
) -> JSONResponse:
    """Suspend a member: they can't sign in or use anything until reactivated."""
    return dispatch(request, caller, "admin.member.suspend", None, On(ids={"user_id": user_id}))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(A + "/members/{user_id}/reactivate", openapi_extra=IDEMPOTENT, response_model=w.MemberChanged)
def reactivate_member(
    user_id: UUID, request: Request, caller: Annotated[Caller, require("org.members.manage", hold=False)]
) -> JSONResponse:
    """Reactivate a suspended member."""
    return dispatch(request, caller, "admin.member.reactivate", None, On(ids={"user_id": user_id}))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(A + "/members/{user_id}/remove", openapi_extra=IDEMPOTENT, response_model=w.MemberChanged)
def remove_member(
    user_id: UUID, request: Request, caller: Annotated[Caller, require("org.members.manage", hold=False)]
) -> JSONResponse:
    """Remove a member: suspended, and every role and delegation taken back."""
    return dispatch(request, caller, "admin.member.remove", None, On(ids={"user_id": user_id}))


@routes.post(A + "/members/{user_id}/tier", openapi_extra=IDEMPOTENT, response_model=w.MemberChanged)
def set_member_tier(
    user_id: UUID,
    body: w.MemberTier,
    request: Request,
    caller: Annotated[Caller, require("org.members.manage", hold=False)],
) -> JSONResponse:
    """Change a member's tier. Only an Owner makes or changes an Owner, nobody changes their own tier,
    and the company always keeps one active Owner."""
    return dispatch(request, caller, "admin.member.tier", body, On(ids={"user_id": user_id}))


@routes.get(A + "/invitations")
def list_invitations(
    auth: Annotated[Authorized, require("org.members.manage")], limit: Limit = 50, cursor: Cursor = None
) -> w.InvitationList:
    """Open invitations."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    return _sql_page(
        w.InvitationList,
        admin_repo.invitation_list(uow.session, org, limit=limit, offset=offset),
        offset,
        limit,
    )


@routes.post(
    A + "/invitations", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.InvitationCreated
)
def create_invitation(
    body: w.InvitationCreate,
    request: Request,
    caller: Annotated[Caller, require("org.members.manage", hold=False)],
) -> JSONResponse:
    """Invite someone. The token is in this response only (sending it by email comes with sign-up)."""
    return dispatch(request, caller, "admin.invitation.create", body)


@routes.post(A + "/invitations/{invitation_id}/withdraw", openapi_extra=IDEMPOTENT, response_model=w.Done)
def withdraw_invitation(
    invitation_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("org.members.manage", hold=False)],
) -> JSONResponse:
    """Withdraw an open invitation."""
    return dispatch(
        request, caller, "admin.invitation.revoke", None, On(ids={"invitation_id": invitation_id})
    )


# ---- roles ----------------------------------------------------------------------------------------
@routes.get(A + "/permissions")
def list_permissions(
    auth: Annotated[Authorized, require("org.roles.manage")], limit: Limit = 200, cursor: Cursor = None
) -> w.PermissionList:
    """The permission catalogue, with each key's separation-of-duties partners."""
    rows = []
    for key, p in sorted(PERMISSIONS.items()):
        partners = sorted({b for a, b in SOD_PAIRS if a == key} | {a for a, b in SOD_PAIRS if b == key})
        rows.append(
            {"key": key, "module": p.module, "scope": p.scope, "tier": p.tier, "external_ok": p.external_ok,
             "field_class": p.field_class, "conflicts_with": partners, "org_tier_only": key in TIER_ONLY_KEYS}
        )  # fmt: skip
    return _page(w.PermissionList, rows, offset_of(cursor), limit)


@routes.get(A + "/roles")
def list_roles(
    auth: Annotated[Authorized, require("org.roles.manage")], limit: Limit = 100, cursor: Cursor = None
) -> w.RoleList:
    """Roles, built-ins first, with their keys."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    return _sql_page(
        w.RoleList, admin_repo.role_list(uow.session, org, limit=limit, offset=offset), offset, limit
    )


@routes.get(A + "/role-templates")
def list_role_templates(
    auth: Annotated[Authorized, require("org.roles.manage")], limit: Limit = 50, cursor: Cursor = None
) -> w.RoleTemplateList:
    """Starting points from the role design (create a custom role from one)."""
    rows = [
        {"key": t.key, "name": t.name, "audience": t.audience, "usual_scopes": list(t.usual_scopes),
         "permissions": list(t.permissions)}
        for t in TEMPLATES
    ]  # fmt: skip
    return _page(w.RoleTemplateList, rows, offset_of(cursor), limit)


@routes.post(A + "/roles", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.Role)
def create_role(
    body: w.RoleCreate, request: Request, caller: Annotated[Caller, require("org.roles.manage", hold=False)]
) -> JSONResponse:
    """Create a custom role. One role can't hold both halves of a separation-of-duties pair."""
    return dispatch(request, caller, "admin.role.create", body, On(etag=_ver))


@routes.post(A + "/roles/{role_id}/clone", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.Role)
def clone_role(
    role_id: UUID,
    body: w.RoleClone,
    request: Request,
    caller: Annotated[Caller, require("org.roles.manage", hold=False)],
) -> JSONResponse:
    """Copy a role (built-ins too) into a new custom role you can change."""
    return dispatch(request, caller, "admin.role.clone", body, On(ids={"role_id": role_id}, etag=_ver))


@routes.patch(
    A + "/roles/{role_id}", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=w.Role
)
def update_role(
    role_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("org.roles.manage", hold=False)],
    body: Annotated[w.RolePatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Rename a custom role or replace its keys (approval keys on a role people hold: only keys you hold)."""
    on = On(ids={"role_id": role_id}, expected_version=if_match(request), etag=_ver)
    return dispatch(request, caller, "admin.role.update", body, on)


@routes.delete(
    A + "/roles/{role_id}", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=w.Done
)
def delete_role(
    role_id: UUID, request: Request, caller: Annotated[Caller, require("org.roles.manage", hold=False)]
) -> JSONResponse:
    """Delete a custom role nobody was ever given."""
    on = On(ids={"role_id": role_id}, expected_version=if_match(request))
    return dispatch(request, caller, "admin.role.delete", None, on)


# ---- branches and projects ------------------------------------------------------------------------
@routes.get(A + "/units")
def list_units(
    auth: Annotated[Authorized, require("org.units.manage")], limit: Limit = 200, cursor: Cursor = None
) -> w.UnitList:
    """The branch tree (branches, divisions, regions) in path order."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    return _sql_page(
        w.UnitList, admin_repo.unit_list(uow.session, org, limit=limit, offset=offset), offset, limit
    )


@routes.post(A + "/units", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.Unit)
def create_unit(
    body: w.UnitCreate, request: Request, caller: Annotated[Caller, require("org.units.manage", hold=False)]
) -> JSONResponse:
    """Add a branch, at the top or under another."""
    return dispatch(request, caller, "admin.unit.create", body, On(etag=_ver))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    A + "/units/{unit_id}", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=w.Unit
)
def update_unit(
    unit_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("org.units.manage", hold=False)],
    body: Annotated[w.UnitPatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Rename a branch."""
    on = On(ids={"unit_id": unit_id}, expected_version=if_match(request), etag=_ver)
    return dispatch(request, caller, "admin.unit.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.delete(
    A + "/units/{unit_id}", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=w.Done
)
def delete_unit(
    unit_id: UUID, request: Request, caller: Annotated[Caller, require("org.units.manage", hold=False)]
) -> JSONResponse:
    """Remove an empty branch (no sub-branches, projects or live grants)."""
    on = On(ids={"unit_id": unit_id}, expected_version=if_match(request))
    return dispatch(request, caller, "admin.unit.delete", None, on)


@routes.get(A + "/projects")
def list_admin_projects(
    auth: Annotated[Authorized, require("org.members.manage")], limit: Limit = 200, cursor: Cursor = None
) -> w.ProjectRefList:
    """Every project's code, name and branch (Owners and Admins; no BOQ or cost), for the role pickers."""
    uow, _ = _s(auth)
    return _page(w.ProjectRefList, admin_repo.project_directory(uow.session), offset_of(cursor), limit)


@projects.post(P + "/move", openapi_extra=IDEMPOTENT, response_model=w.ProjectMoved)
def move_project(
    project_id: UUID,
    body: w.ProjectMove,
    request: Request,
    caller: Annotated[Caller, require("project.move", project="project_id", hold=False)],
) -> JSONResponse:
    """Move a project to another branch. This changes who sees it, so you also need project.create there."""
    return dispatch(request, caller, "admin.project.move", body, On(project_id))


# ---- role assignments and delegations -------------------------------------------------------------
@routes.get(A + "/assignments")
def list_assignments(
    auth: Annotated[Authorized, require("org.members.manage")],
    f: Annotated[w.AssignmentFilter, Query()],
    limit: Limit = 100,
    cursor: Cursor = None,
) -> w.AssignmentList:
    """Who holds which role where."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    flt = {"user": f.user_id, "role": f.role_id, "scope": f.scope_id, "revoked": f.include_revoked}
    rows = admin_repo.assignment_list(uow.session, org, flt | {"limit": limit, "offset": offset})
    return _sql_page(w.AssignmentList, rows, offset, limit)


@routes.post(A + "/assignments", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.Assignment)
def create_assignment(
    body: w.AssignmentCreate,
    request: Request,
    caller: Annotated[Caller, require("org.members.manage", hold=False)],
) -> JSONResponse:
    """Give a role on the company, a branch or a project. Owners can give any role; Admins can't give
    approval keys they don't hold; nobody gives themselves anything."""
    return dispatch(request, caller, "admin.assignment.create", body)


@routes.post(A + "/assignments/{assignment_id}/revoke", openapi_extra=IDEMPOTENT, response_model=w.Assignment)
def revoke_assignment(
    assignment_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("org.members.manage", hold=False)],
) -> JSONResponse:
    """Take a role back (takes effect on the person's next request)."""
    return dispatch(
        request, caller, "admin.assignment.revoke", None, On(ids={"assignment_id": assignment_id})
    )


@projects.get(P + "/members")
def list_project_members(
    auth: Annotated[Authorized, require("project.members.manage", project="project_id")],
    limit: Limit = 100,
    cursor: Cursor = None,
    include_revoked: Include = False,
) -> w.AssignmentList:
    """Roles given on this project (project administrators)."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    flt = {"scope": project_of(auth), "revoked": include_revoked, "limit": limit, "offset": offset}
    rows = admin_repo.assignment_list(uow.session, org, flt)
    return _sql_page(w.AssignmentList, rows, offset, limit)


@projects.get(P + "/member-candidates")
def search_member_candidates(
    project_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("project.members.manage", project="project_id", hold=False)],
    q: Annotated[str, Query(min_length=3, max_length=80, description="Part of a name or email")],
) -> w.CandidateList:
    """Find active company members to add to this project: name and email only, at most 20, and every
    search is logged (so project administrators can add people without the company member list)."""

    def run(uow: UnitOfWork) -> list[dict[str, Any]]:
        uow.require("project.members.manage", uow.project(project_id))
        rows = admin_repo.member_candidates(uow.session, caller.org_id, q.strip(), limit=20)
        uow.audit(
            AuditEntry(
                action="project.members.manage",
                actor_kind=caller.kind,
                actor_user_id=caller.user_id,
                subject_type="project",
                subject_id=project_id,
                detail={"search": "member-candidates", "query_length": len(q.strip()), "results": len(rows)},
                ip=str(caller.client_ip) if caller.client_ip else None,
            )
        )
        return rows

    rows = transaction(request.app.state.platform.runtime, caller, run, commit=True)
    return w.CandidateList.model_validate({"people": rows})


@projects.get(P + "/grantable-roles")
def list_grantable_roles(
    auth: Annotated[Authorized, require("project.members.manage", project="project_id")],
) -> w.GrantableRoleList:
    """Roles you may give on this project: only roles whose permissions you hold here."""
    rows = grantable_roles(auth.uow, auth.resource)
    return w.GrantableRoleList.model_validate({"roles": [_kit.dump(w.GrantableRole, r) for r in rows]})


@projects.post(P + "/members", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.Assignment)
def add_project_member(
    project_id: UUID,
    body: ProjectGrant,
    request: Request,
    caller: Annotated[Caller, require("project.members.manage", project="project_id", hold=False)],
) -> JSONResponse:
    """Give a role on this project. A project administrator gives only roles whose keys they hold here."""
    return dispatch(request, caller, "project.member.grant", body, On(project_id))


@projects.post(P + "/members/{assignment_id}/revoke", openapi_extra=IDEMPOTENT, response_model=w.Assignment)
def revoke_project_member(
    project_id: UUID,
    assignment_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("project.members.manage", project="project_id", hold=False)],
) -> JSONResponse:
    """Take back a role given on this project."""
    return dispatch(
        request, caller, "project.member.revoke", None, On(project_id, {"assignment_id": assignment_id})
    )


@routes.get(A + "/delegations")
def list_delegations(
    auth: Annotated[Authorized, require("org.members.manage")],
    limit: Limit = 100,
    cursor: Cursor = None,
    include_revoked: Include = False,
) -> w.DelegationList:
    """Delegations, live first."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    rows = admin_repo.delegation_list(uow.session, org, revoked=include_revoked, limit=limit, offset=offset)
    return _sql_page(w.DelegationList, rows, offset, limit)


@routes.post(A + "/delegations", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.Delegation)
def create_delegation(
    body: w.DelegationCreate,
    request: Request,
    caller: Annotated[Caller, require("org.members.manage", hold=False)],
) -> JSONResponse:
    """Lend some of one person's keys to another on a scope for up to 30 days."""
    return dispatch(request, caller, "admin.delegation.create", body)


@routes.post(A + "/delegations/{delegation_id}/revoke", openapi_extra=IDEMPOTENT, response_model=w.Delegation)
def revoke_delegation(
    delegation_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("org.members.manage", hold=False)],
) -> JSONResponse:
    """End a delegation early."""
    return dispatch(
        request, caller, "admin.delegation.revoke", None, On(ids={"delegation_id": delegation_id})
    )


# ---- access rules ---------------------------------------------------------------------------------
@routes.get(A + "/policies")
def list_policies(
    auth: Annotated[Authorized, require("org.policies.manage")], limit: Limit = 100, cursor: Cursor = None
) -> w.PolicyList:
    """Access rules: office network, registered devices, hours and days, MFA, offline."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    return _sql_page(
        w.PolicyList, admin_repo.policy_list(uow.session, org, limit=limit, offset=offset), offset, limit
    )


@routes.get(A + "/policies/preview")
def preview_policies(
    auth: Annotated[Authorized, require("org.policies.manage")],
    q: Annotated[w.PolicyPreview, Query()],
) -> w.PolicyPreviewOut:
    """What the enabled rules would do to a made-up request (a person, an IP, a time)."""
    out = preview(auth.uow, q)
    return w.PolicyPreviewOut(effect=out.effect, policy_id=out.policy_id, reason=out.reason)


@routes.post(A + "/policies", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.Policy)
def create_policy(
    body: w.PolicyCreate,
    request: Request,
    caller: Annotated[Caller, require("org.policies.manage", hold=False)],
) -> JSONResponse:
    """Add an access rule. Refused when it would block you as you are now, unless allow_self_block."""
    return dispatch(request, caller, "admin.policy.create", body, On(etag=_ver))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    A + "/policies/{policy_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=w.Policy,
)
def update_policy(
    policy_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("org.policies.manage", hold=False)],
    body: Annotated[w.PolicyPatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change an access rule (merge patch)."""
    on = On(ids={"policy_id": policy_id}, expected_version=if_match(request), etag=_ver)
    return dispatch(request, caller, "admin.policy.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.delete(
    A + "/policies/{policy_id}", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=w.Done
)
def delete_policy(
    policy_id: UUID, request: Request, caller: Annotated[Caller, require("org.policies.manage", hold=False)]
) -> JSONResponse:
    """Remove an access rule."""
    on = On(ids={"policy_id": policy_id}, expected_version=if_match(request))
    return dispatch(request, caller, "admin.policy.delete", None, on)


# ---- multi-factor sign-in rules ---------------------------------------------------------------------
@routes.get(A + "/mfa/policies")
def list_mfa_policies(
    auth: Annotated[Authorized, require("org.policies.manage")], limit: Limit = 100, cursor: Cursor = None
) -> w.MfaPolicyList:
    """MFA rules for the company, branches, roles and people. The most specific one wins."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    rows = mfa_repo.policy_list(uow.session, org, limit=limit, offset=offset)
    return _sql_page(w.MfaPolicyList, rows, offset, limit)


@routes.post(A + "/mfa/policies", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.MfaPolicy)
def create_mfa_policy(
    body: w.MfaPolicyCreate,
    request: Request,
    caller: Annotated[Caller, require("org.policies.manage", hold=False)],
) -> JSONResponse:
    """Add an MFA rule (one per target). Owners, Admins and approvers always need MFA whatever it says."""
    return dispatch(request, caller, "admin.mfa.policy.create", body, On(etag=_ver))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    A + "/mfa/policies/{policy_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=w.MfaPolicy,
)
def update_mfa_policy(
    policy_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("org.policies.manage", hold=False)],
    body: Annotated[w.MfaPolicyPatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change an MFA rule's setting or grace days (merge patch)."""
    on = On(ids={"policy_id": policy_id}, expected_version=if_match(request), etag=_ver)
    return dispatch(request, caller, "admin.mfa.policy.update", body, on)


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.delete(
    A + "/mfa/policies/{policy_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=w.Done,
)
def delete_mfa_policy(
    policy_id: UUID, request: Request, caller: Annotated[Caller, require("org.policies.manage", hold=False)]
) -> JSONResponse:
    """Remove an MFA rule (the next less specific one applies)."""
    on = On(ids={"policy_id": policy_id}, expected_version=if_match(request))
    return dispatch(request, caller, "admin.mfa.policy.delete", None, on)


@routes.get(A + "/mfa/status")
def get_mfa_status(
    auth: Annotated[Authorized, require("org.policies.manage")], user_id: Annotated[UUID, Query()]
) -> w.MfaStatus:
    """What the MFA rules mean for one member now: the setting, the rule that decides it, grace, floor."""
    return status_out(auth.uow, user_id, status_for(auth.uow, user_id), own=False)


@routes.get(A + "/mfa/exceptions")
def list_mfa_exceptions(
    auth: Annotated[Authorized, require("org.policies.manage")],
    limit: Limit = 100,
    cursor: Cursor = None,
    live: Annotated[bool, Query(description="Only exceptions in force now")] = False,
) -> w.MfaExceptionList:
    """People excused from a Required rule, live first, with the reason and the end date."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    rows = mfa_repo.exception_list(uow.session, org, live=live, limit=limit, offset=offset)
    return _sql_page(w.MfaExceptionList, rows, offset, limit)


@routes.post(A + "/mfa/exceptions", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.MfaException)
def create_mfa_exception(
    body: w.MfaExceptionCreate,
    request: Request,
    caller: Annotated[Caller, require("org.policies.manage", hold=False)],
) -> JSONResponse:
    """Excuse one person for up to 30 days, with a reason (logged). Refused for Owners, Admins, approvers."""
    return dispatch(request, caller, "admin.mfa.exception.create", body, On())


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.post(
    A + "/mfa/exceptions/{exception_id}/revoke", openapi_extra=IDEMPOTENT, response_model=w.MfaException
)
def revoke_mfa_exception(
    exception_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("org.policies.manage", hold=False)],
) -> JSONResponse:
    """End an exception now."""
    return dispatch(
        request, caller, "admin.mfa.exception.revoke", None, On(ids={"exception_id": exception_id})
    )


@routes.get(A + "/mfa/recoveries")
def list_mfa_recoveries(
    auth: Annotated[Authorized, require("org.members.manage")], limit: Limit = 50, cursor: Cursor = None
) -> w.MfaRecoveryList:
    """Lost-factor resets, newest first."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    rows = mfa_repo.recovery_list(uow.session, org, limit=limit, offset=offset)
    return _sql_page(w.MfaRecoveryList, rows, offset, limit)


@routes.post(A + "/mfa/recoveries", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.MfaRecovery)
def create_mfa_recovery(
    body: w.MfaRecoveryCreate,
    request: Request,
    caller: Annotated[Caller, require("org.members.manage", hold=False)],
) -> JSONResponse:
    """Reset someone's lost factor: approved now by an Owner other than them, or recorded for Shasmi
    support's identity check. Never by email alone. They enrol a new factor at their next sign-in."""
    return dispatch(request, caller, "admin.mfa.recovery.create", body, On())


# ---- devices and support ---------------------------------------------------------------------------
@routes.get(A + "/devices")
def list_devices(
    auth: Annotated[Authorized, require("org.policies.manage")],
    limit: Limit = 100,
    cursor: Cursor = None,
    state: Annotated[Literal["PENDING", "APPROVED", "REVOKED"] | None, Query()] = None,
) -> w.DeviceList:
    """Desktop devices; a device counts as registered once approved here."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    rows = admin_repo.device_list(uow.session, org, state=state, limit=limit, offset=offset)
    return _sql_page(w.DeviceList, rows, offset, limit)


@routes.post(A + "/devices/{device_id}/approve", openapi_extra=IDEMPOTENT, response_model=w.Device)
def approve_device(
    device_id: UUID, request: Request, caller: Annotated[Caller, require("org.policies.manage", hold=False)]
) -> JSONResponse:
    """Approve a device (rules that need a registered device then let it in)."""
    return dispatch(request, caller, "admin.device.approve", None, On(ids={"device_id": device_id}))


@routes.post(A + "/devices/{device_id}/revoke", openapi_extra=IDEMPOTENT, response_model=w.Device)
def revoke_device(
    device_id: UUID, request: Request, caller: Annotated[Caller, require("org.policies.manage", hold=False)]
) -> JSONResponse:
    """Revoke a device (its offline access ends too)."""
    return dispatch(request, caller, "admin.device.revoke", None, On(ids={"device_id": device_id}))


@routes.get(A + "/support-grants")
def list_support_grants(
    auth: Annotated[Authorized, require("support.grant")], limit: Limit = 50, cursor: Cursor = None
) -> w.SupportGrantList:
    """Support access to the company, live first."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    return _sql_page(
        w.SupportGrantList,
        admin_repo.support_list(uow.session, org, limit=limit, offset=offset),
        offset,
        limit,
    )


@routes.post(A + "/support-grants", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.SupportGrant)
def create_support_grant(
    body: w.SupportGrantCreate,
    request: Request,
    caller: Annotated[Caller, require("support.grant", hold=False)],
) -> JSONResponse:
    """Let Shasmi support in for up to 72 hours (Owners only). Every support request is logged."""
    support_user = request.app.state.adapters.support.on_duty_user(caller.org_id)
    if support_user is None:
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "Support access isn't set up yet")
    cmd = SupportCommand(**body.model_dump(), support_user_id=support_user)
    return dispatch(request, caller, "admin.support.grant", cmd)


@routes.post(A + "/support-grants/{grant_id}/revoke", openapi_extra=IDEMPOTENT, response_model=w.SupportGrant)
def revoke_support_grant(
    grant_id: UUID, request: Request, caller: Annotated[Caller, require("support.grant", hold=False)]
) -> JSONResponse:
    """End support access early."""
    return dispatch(request, caller, "admin.support.revoke", None, On(ids={"grant_id": grant_id}))


@routes.get(A + "/support/identity-checks")
def list_support_checks(
    auth: Annotated[Authorized, require("support.identity.verify")], limit: Limit = 50, cursor: Cursor = None
) -> w.MfaRecoveryList:
    """Shasmi support: lost-factor resets in this company waiting for an identity check, oldest first."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    rows = mfa_repo.support_checks(uow.session, org, limit=limit, offset=offset)
    return _sql_page(w.MfaRecoveryList, rows, offset, limit)


@routes.post(
    A + "/mfa/recoveries/{recovery_id}/support-verify", openapi_extra=IDEMPOTENT, response_model=w.MfaRecovery
)
def support_verify_recovery(
    recovery_id: UUID,
    body: w.SupportCheckVerify,
    request: Request,
    caller: Annotated[Caller, require("support.identity.verify", hold=False)],
) -> JSONResponse:
    """Shasmi support: the identity check is done, so the lost factor is removed (they enrol a new one)."""
    return dispatch(
        request, caller, "admin.mfa.recovery.support_verify", body, On(ids={"recovery_id": recovery_id})
    )


# ---- approval limits and settings -------------------------------------------------------------------
@routes.get(A + "/approval-limits")
def list_approval_limits(
    auth: Annotated[Authorized, require("org.roles.manage")], limit: Limit = 100, cursor: Cursor = None
) -> w.LimitList:
    """The most each role may approve per approval key."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    return _sql_page(
        w.LimitList, admin_repo.limit_list(uow.session, org, limit=limit, offset=offset), offset, limit
    )


@routes.post(A + "/approval-limits", status_code=201, openapi_extra=IDEMPOTENT, response_model=w.Limit)
def create_approval_limit(
    body: w.LimitCreate, request: Request, caller: Annotated[Caller, require("org.roles.manage", hold=False)]
) -> JSONResponse:
    """Set a role's limit for an approval key (above it, the request goes to the next approver)."""
    return dispatch(request, caller, "admin.limit.create", body, On(etag=_ver))


# registry-allow-duplicate: route glue, one per operation; the command it sends differs
@routes.patch(
    A + "/approval-limits/{limit_id}",
    openapi_extra=VERSIONED,
    responses=VERSIONED_RESPONSES,
    response_model=w.Limit,
)
def update_approval_limit(
    limit_id: UUID,
    request: Request,
    caller: Annotated[Caller, require("org.roles.manage", hold=False)],
    body: Annotated[w.LimitPatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change a limit's amount."""
    on = On(ids={"limit_id": limit_id}, expected_version=if_match(request), etag=_ver)
    return dispatch(request, caller, "admin.limit.update", body, on)


@routes.get(A + "/settings", response_model=w.Settings)
def get_settings(auth: Annotated[Authorized, require("org.policies.manage")]) -> JSONResponse:
    """Security settings. The ETag is the version, for If-Match."""
    uow, org = _s(auth)
    row = admin_repo.settings_get(uow.session, org)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    body = _kit.dump(w.Settings, row)
    return JSONResponse(body, headers={"ETag": f'"{body["version"]}"', "Cache-Control": "no-store"})


@routes.patch(
    A + "/settings", openapi_extra=VERSIONED, responses=VERSIONED_RESPONSES, response_model=w.Settings
)
def update_settings(
    request: Request,
    caller: Annotated[Caller, require("org.policies.manage", hold=False)],
    body: Annotated[w.SettingsPatch, Body(media_type=MERGE)],
) -> JSONResponse:
    """Change security settings (merge patch)."""
    return dispatch(
        request, caller, "admin.settings.update", body, On(expected_version=if_match(request), etag=_ver)
    )


# ---- audit and review -----------------------------------------------------------------------------
Table = Literal[
    "roles",
    "role_permissions",
    "role_assignments",
    "org_memberships",
    "support_access_grants",
    "access_policies",
    "package_access",
    "delegations",
    "approval_limits",
]


@routes.get(A + "/audit/events")
def list_audit_events(
    auth: Annotated[Authorized, require("org.audit.read")],
    f: Annotated[w.AuditFilter, Query()],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> w.AuditEventList:
    """The audit trail, newest first: every change, sign-up, join and support visit, with who did it."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    filters = {"actor": f.actor_user_id, "kind": f.actor_kind, "action": f.action,
               "since": f.since, "until": f.until}  # fmt: skip
    rows = admin_repo.audit_events(uow.session, org, filters=filters, limit=limit, offset=offset)
    return _sql_page(w.AuditEventList, rows, offset, limit)


@routes.get(A + "/audit/changes")
def list_permission_changes(
    auth: Annotated[Authorized, require("org.audit.read")],
    limit: Limit = 50,
    cursor: Cursor = None,
    table: Annotated[Table | None, Query()] = None,
) -> w.ChangeList:
    """Every permission change (written by the database), newest first."""
    uow, org = _s(auth)
    offset = offset_of(cursor)
    rows = admin_repo.change_log(uow.session, org, tbl=table, limit=limit, offset=offset)
    return _sql_page(w.ChangeList, rows, offset, limit)


@routes.get(A + "/access-review")
def get_access_review(
    auth: Annotated[Authorized, require("org.audit.read")],
    f: Annotated[w.ReviewFilter, Query()],
    limit: Limit = 100,
    cursor: Cursor = None,
) -> w.AccessReview:
    """Who can do what where: every live role grant, delegation and tier, external and expiring first.
    Filter by person, by key ("who can certify IPCs?") or by project."""
    uow, org = _s(auth)
    project, project_id = None, f.project_id
    if project_id is not None:
        found = [p for p in admin_repo.project_directory(uow.session) if p["id"] == project_id]
        if found:
            units = {u["id"]: u["path"] for u in admin_repo.unit_list(uow.session, org)}
            project = Resource(org, project_id, units.get(found[0]["unit_id"]))
        else:
            project = uow.project(project_id)
    rows = access_review(uow, user=f.user_id, key=f.key, project=project)
    return _page(w.AccessReview, rows, offset_of(cursor), limit)


# ---- seams: SSO, plan, billing --------------------------------------------------------------------
@routes.get(A + "/sso")
def get_sso(request: Request, auth: Annotated[Authorized, require("org.sso.manage")]) -> w.SsoInfo:
    """Company single sign-on: providers and verified domains (set-up comes later)."""
    uow, org = _s(auth)
    return w.SsoInfo(
        available=request.app.state.adapters.sso.available(),
        providers=[w.SsoProvider.model_validate(r) for r in admin_repo.sso_list(uow.session, org)],
    )


def _org(auth: Authorized) -> dict[str, Any]:
    uow, org = _s(auth)
    row = admin_repo.org_get(uow.session, org)
    if row is None:
        raise ShasmiError(ProblemType.NOT_FOUND, "Not found")
    return row


@routes.get(A + "/plan")
def get_plan(auth: Annotated[Authorized, require("org.billing")]) -> w.PlanInfo:
    """How the company is hosted (shared, own subdomain, own database) and what that includes."""
    row = _org(auth)
    return w.PlanInfo(tier=row["tier"], company_code=row["slug"], features=PLAN_FEATURES[row["tier"]])


@routes.get(A + "/billing")
def get_billing(request: Request, auth: Annotated[Authorized, require("org.billing")]) -> w.BillingInfo:
    """Seats in use and left."""
    row = _org(auth)
    seats = request.app.state.adapters.billing.seats_available(row["id"])
    return w.BillingInfo(active_members=int(row["active_members"]), seats_available=int(seats))
