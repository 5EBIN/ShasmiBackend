"""Wire models for the company admin area."""

from __future__ import annotations

from datetime import datetime, time
from ipaddress import ip_network
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BeforeValidator, Field, model_validator

from shasmi.api.types import Amount, Qty, StrictModel

__all__ = [
    "AccessReview",
    "AccessRow",
    "Assignment",
    "AssignmentCreate",
    "AssignmentFilter",
    "AssignmentList",
    "AuditEvent",
    "AuditEventList",
    "AuditFilter",
    "BillingInfo",
    "Candidate",
    "CandidateList",
    "Capabilities",
    "Change",
    "ChangeList",
    "Delegation",
    "DelegationCreate",
    "DelegationList",
    "Device",
    "DeviceList",
    "Done",
    "GrantableRole",
    "GrantableRoleList",
    "Invitation",
    "InvitationCreate",
    "InvitationCreated",
    "InvitationList",
    "Limit",
    "LimitCreate",
    "LimitList",
    "LimitPatch",
    "Member",
    "MemberChanged",
    "MemberList",
    "MemberTier",
    "MfaException",
    "MfaExceptionCreate",
    "MfaExceptionList",
    "MfaPolicy",
    "MfaPolicyCreate",
    "MfaPolicyList",
    "MfaPolicyPatch",
    "MfaRecovery",
    "MfaRecoveryCreate",
    "MfaRecoveryList",
    "MfaStatus",
    "PageQuery",
    "Permission",
    "PermissionList",
    "PlanInfo",
    "Policy",
    "PolicyCreate",
    "PolicyList",
    "PolicyPatch",
    "PolicyPreview",
    "PolicyPreviewOut",
    "ProjectMove",
    "ProjectMoved",
    "ProjectRef",
    "ProjectRefList",
    "Reason",
    "ReasonText",
    "ReviewFilter",
    "Role",
    "RoleClone",
    "RoleCreate",
    "RoleList",
    "RolePatch",
    "RoleTemplate",
    "RoleTemplateList",
    "Settings",
    "SettingsPatch",
    "SsoInfo",
    "SsoProvider",
    "SupportAccess",
    "SupportCheckVerify",
    "SupportGrant",
    "SupportGrantCreate",
    "SupportGrantList",
    "Unit",
    "UnitCreate",
    "UnitList",
    "UnitPatch",
]

Tier = Literal["OWNER", "ADMIN", "BILLING", "MEMBER", "EXTERNAL"]
Status = Literal["INVITED", "ACTIVE", "SUSPENDED"]
Audience = Literal["INTERNAL", "EXTERNAL"]
Effect = Literal["DENY_SIGNIN", "DENY_ACCESS", "READ_ONLY", "STEP_UP"]
AdminScope = Literal["ORG", "UNIT", "PROJECT"]
Name = Annotated[str, Field(min_length=1, max_length=120)]
Factor = Literal["totp", "phone", "webauthn"]
ReasonText = Annotated[str, Field(min_length=3, max_length=500)]
PermKey = Annotated[str, Field(min_length=3, max_length=64, pattern=r"^[a-z][a-z_]*(\.[a-z_]+)+$")]
RoleKey = Annotated[str, Field(min_length=2, max_length=40, pattern=r"^[A-Z][A-Z0-9_]*$")]
UnitKey = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[a-z0-9_]+$")]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


def _cidr(v: str) -> str:
    try:
        return str(ip_network(v, strict=False))
    except ValueError:
        raise ValueError("not an IP range like 10.20.0.0/16") from None


Cidr = Annotated[str, Field(min_length=3, max_length=49), AfterValidator(_cidr)]
Day = Annotated[int, Field(ge=1, le=7)]


class PageQuery(StrictModel):
    """Paging for a list whose filters are a query model. The model sees the whole query string and refuses
    unknown inputs, so `limit` and `cursor` live in it too (FastAPI "Query Parameter Models",
    https://fastapi.tiangolo.com/tutorial/query-param-models/). Same bounds as `api.routes._http`."""

    limit: Annotated[int, Field(ge=1, le=200)] = 100
    cursor: Annotated[str | None, Field(max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")] = None


class AssignmentFilter(PageQuery):
    """Filters for the assignment list."""

    user_id: UUID | None = None
    role_id: UUID | None = None
    scope_id: UUID | None = None
    include_revoked: bool = False


class ReviewFilter(PageQuery):
    """Filters for the access review: a person, a key ("who can certify IPCs?") or a project."""

    user_id: UUID | None = None
    key: Annotated[str, Field(max_length=64, pattern=r"^[a-z][a-z_.]+$")] | None = None
    project_id: UUID | None = None


class Reason(StrictModel):
    """Why (kept in the change log)."""

    reason: ReasonText | None = None


# ---- members ------------------------------------------------------------------------------------
class Member(StrictModel):
    """A member: their tier (Owner, Admin, Billing, Member, External), status and live grant count."""

    user_id: UUID
    name: str
    email: str
    tier: Tier
    status: Status
    joined_at: datetime | None = None
    live_grants: int = 0


class MemberList(StrictModel):
    """A page of members."""

    items: list[Member]
    next_cursor: str | None = None


class MemberTier(StrictModel):
    """A member's new tier. Only an Owner makes or changes an Owner; nobody changes their own."""

    tier: Tier
    reason: ReasonText | None = None


class Invitation(StrictModel):
    """An open invitation."""

    id: UUID
    email: str
    tier: Tier
    invited_by: UUID
    invited_by_name: str | None = None
    expires_at: datetime


class InvitationList(StrictModel):
    """Open invitations."""

    items: list[Invitation]
    next_cursor: str | None = None


class InvitationCreate(StrictModel):
    """Invite someone by email (Owners can't be invited: make an Admin an Owner instead)."""

    email: Annotated[
        str,
        BeforeValidator(lambda v: v.strip().lower() if isinstance(v, str) else v),
        Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
    ]
    tier: Literal["ADMIN", "BILLING", "MEMBER", "EXTERNAL"] = "MEMBER"
    expires_in_days: Annotated[int, Field(ge=1, le=30)] = 7


class InvitationCreated(StrictModel):
    """The invitation and its one-time token (shown once; only its hash is stored)."""

    invitation: Invitation
    token: str


# ---- roles --------------------------------------------------------------------------------------
class Permission(StrictModel):
    """One catalogue key."""

    key: str
    module: str
    scope: str
    tier: Literal["LOW", "HIGH", "CRITICAL"]
    external_ok: bool
    field_class: str | None = None
    conflicts_with: list[str] = Field(default_factory=list)
    org_tier_only: bool = False


class PermissionList(StrictModel):
    """The permission catalogue."""

    items: list[Permission]
    next_cursor: str | None = None


class Role(StrictModel):
    """A role: a named set of permission keys. Built-in roles are read-only (clone to change)."""

    id: UUID
    key: str
    name: str
    audience: Audience
    is_system: bool
    permissions: list[str]
    live_grants: int = 0
    version: int


class RoleList(StrictModel):
    """Roles, built-ins first."""

    items: list[Role]
    next_cursor: str | None = None


class RoleCreate(StrictModel):
    """A custom role. A role can't hold both halves of a separation-of-duties pair."""

    key: RoleKey
    name: Name
    audience: Audience = "INTERNAL"
    permissions: Annotated[list[PermKey], Field(max_length=100)] = Field(default_factory=list)


class RolePatch(StrictModel):
    """Rename a custom role or replace its keys (keys only when `permissions` is sent)."""

    name: Name | None = None
    permissions: Annotated[list[PermKey], Field(max_length=100, default_factory=list)]


class RoleClone(StrictModel):
    """Copy a role (built-in or custom) into a new custom role."""

    key: RoleKey
    name: Name


class RoleTemplate(StrictModel):
    """A starting point from the RBAC design matrix (create a custom role from it)."""

    key: str
    name: str
    audience: Audience
    usual_scopes: list[str]
    permissions: list[str]


class RoleTemplateList(StrictModel):
    """Role templates."""

    items: list[RoleTemplate]
    next_cursor: str | None = None


# ---- branches and projects ------------------------------------------------------------------------
class Unit(StrictModel):
    """A branch, division or region. `path` is its place in the tree, like uae.dubai.mep."""

    id: UUID
    path: str
    name: str
    parent_path: str | None = None
    projects: int = 0
    version: int


class UnitList(StrictModel):
    """The branch tree in path order."""

    items: list[Unit]
    next_cursor: str | None = None


class UnitCreate(StrictModel):
    """A new branch under `parent_id` (top level when absent)."""

    key: UnitKey
    name: Name
    parent_id: UUID | None = None


class UnitPatch(StrictModel):
    """Rename a branch."""

    name: Name


class ProjectRef(StrictModel):
    """A project as the admin pickers show it."""

    id: UUID
    code: str
    name: str
    unit_id: UUID | None = None
    archived_at: datetime | None = None
    version: int


class ProjectRefList(StrictModel):
    """Projects you can see."""

    items: list[ProjectRef]
    next_cursor: str | None = None


class ProjectMove(StrictModel):
    """Put a project in a branch (null: directly under the company)."""

    unit_id: UUID | None = None
    reason: ReasonText


# ---- grants ---------------------------------------------------------------------------------------
class Assignment(StrictModel):
    """A role given to a person on a scope, for a time window."""

    id: UUID
    user_id: UUID
    user_name: str | None = None
    role_id: UUID
    role_name: str
    audience: Audience
    scope_kind: str
    scope_id: UUID
    scope_label: str | None = None
    valid_from: datetime
    valid_until: datetime | None = None
    granted_by: UUID
    granted_by_name: str | None = None
    reason: str
    revoked_at: datetime | None = None
    revoked_by: UUID | None = None


class AssignmentList(StrictModel):
    """A page of assignments."""

    items: list[Assignment]
    next_cursor: str | None = None


class AssignmentCreate(StrictModel):
    """Give `role_id` to `user_id` on a scope. External roles need an end date within 90 days.
    Package and bill grants come with the procurement and BOQ screens."""

    user_id: UUID
    role_id: UUID
    scope_kind: AdminScope
    scope_id: UUID | None = None  # the unit or project; absent for ORG
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    reason: ReasonText

    @model_validator(mode="after")
    def _window(self) -> AssignmentCreate:
        if self.scope_kind != "ORG" and self.scope_id is None:
            raise ValueError("scope_id is required for UNIT and PROJECT")
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("valid_until must be after valid_from")
        return self


class Delegation(StrictModel):
    """Keys one person lends another on a scope, for up to 30 days."""

    id: UUID
    from_user_id: UUID
    from_name: str | None = None
    to_user_id: UUID
    to_name: str | None = None
    scope_kind: str
    scope_id: UUID
    permission_keys: list[str]
    valid_until: datetime
    reason: str
    revoked_at: datetime | None = None


class DelegationList(StrictModel):
    """A page of delegations."""

    items: list[Delegation]
    next_cursor: str | None = None


class DelegationCreate(StrictModel):
    """Lend some of `from_user_id`'s keys on a scope to `to_user_id` (both stay accountable)."""

    from_user_id: UUID
    to_user_id: UUID
    permission_keys: Annotated[list[PermKey], Field(min_length=1, max_length=30)]
    scope_kind: AdminScope
    scope_id: UUID | None = None
    valid_until: datetime
    reason: ReasonText


# ---- access rules -------------------------------------------------------------------------------
class _PolicyFields(StrictModel):
    name: Name
    effect: Effect
    applies_role_id: UUID | None = None
    applies_audience: Audience | None = None
    allowed_cidrs: Annotated[list[Cidr], Field(max_length=50, default_factory=list)]
    require_registered_device: bool = False
    require_aal2: bool = False
    allowed_days: Annotated[list[Day], Field(max_length=7, default_factory=list)]
    allowed_from: time | None = None
    allowed_to: time | None = None
    allow_offline: bool = True
    enabled: bool = True


def _check_rule(p: Any) -> None:
    if (p.allowed_from is None) != (p.allowed_to is None):
        raise ValueError("give both allowed_from and allowed_to, or neither")
    if not (
        p.allowed_cidrs
        or p.require_registered_device
        or p.require_aal2
        or p.allowed_days
        or p.allowed_from
        or not p.allow_offline
    ):
        raise ValueError("a rule needs at least one condition")


class Policy(_PolicyFields):
    """An access rule. Rules only take rights away, and the strongest broken rule wins."""

    id: UUID
    created_by: UUID
    created_at: datetime
    version: int


class PolicyList(StrictModel):
    """Access rules."""

    items: list[Policy]
    next_cursor: str | None = None


class PolicyCreate(_PolicyFields):
    """A new access rule. A rule that would block you as you are now is refused unless
    `allow_self_block` is true."""

    allow_self_block: bool = False

    @model_validator(mode="after")
    def _ok(self) -> PolicyCreate:
        _check_rule(self)
        return self


class PolicyPatch(StrictModel):
    """Change an access rule (merge patch)."""

    name: Name | None = None
    effect: Effect | None = None
    applies_role_id: UUID | None = None
    applies_audience: Audience | None = None
    allowed_cidrs: Annotated[list[Cidr], Field(max_length=50, default_factory=list)]
    require_registered_device: bool | None = None
    require_aal2: bool | None = None
    allowed_days: Annotated[list[Day], Field(max_length=7, default_factory=list)]
    allowed_from: time | None = None
    allowed_to: time | None = None
    allow_offline: bool | None = None
    enabled: bool | None = None
    allow_self_block: bool = False


class PolicyPreview(StrictModel):
    """Try the rules on a made-up request (any field left out takes your own request's value)."""

    user_id: UUID | None = None
    client_ip: Annotated[str, Field(max_length=45)] | None = None
    at: datetime | None = None
    aal: Literal["aal1", "aal2"] | None = None
    device_registered: bool | None = None
    offline: bool | None = None
    signing_in: bool = False


class PolicyPreviewOut(StrictModel):
    """What the rules would do: no effect, or the strongest effect and the rule behind it."""

    effect: Effect | None = None
    policy_id: UUID | None = None
    reason: str | None = None


# ---- devices, support, limits, settings -----------------------------------------------------------
class Device(StrictModel):
    """A desktop device. It counts as registered once an Admin approves it."""

    id: UUID
    user_id: UUID
    user_name: str | None = None
    name: str | None = None
    last_online_at: datetime
    grace_until: datetime
    approved_at: datetime | None = None
    approved_by: UUID | None = None
    approved_by_name: str | None = None
    revoked_at: datetime | None = None


class DeviceList(StrictModel):
    """Devices: waiting first."""

    items: list[Device]
    next_cursor: str | None = None


class SupportGrant(StrictModel):
    """Shasmi support's access to the company, ending by itself at `expires_at`."""

    id: UUID
    scope: Literal["READ", "READ_WRITE"]
    reason: str
    expires_at: datetime
    revoked_at: datetime | None = None
    granted_by: UUID
    granted_by_name: str | None = None


class SupportGrantList(StrictModel):
    """Support grants, live first."""

    items: list[SupportGrant]
    next_cursor: str | None = None


class SupportGrantCreate(StrictModel):
    """Let support in (READ by default) for up to 72 hours."""

    scope: Literal["READ", "READ_WRITE"] = "READ"
    hours: Annotated[int, Field(ge=1, le=72)] = 24
    reason: ReasonText


class Limit(StrictModel):
    """The most a role may approve with one approval key."""

    id: UUID
    role_id: UUID
    role_name: str
    permission_key: str
    max_amount: Amount
    currency: str
    version: int


class LimitList(StrictModel):
    """Approval limits."""

    items: list[Limit]
    next_cursor: str | None = None


class LimitCreate(StrictModel):
    """A new approval limit for a role and an approval key."""

    role_id: UUID
    permission_key: PermKey
    max_amount: Amount
    currency: Currency


class LimitPatch(StrictModel):
    """Change a limit's amount."""

    max_amount: Amount
    currency: Currency | None = None


class Settings(StrictModel):
    """Company security settings."""

    sod_mode: Literal["STRICT", "SELF_APPROVE"]
    mfa_required: bool
    session_idle_minutes: int
    session_absolute_hours: int
    offline_grace_days: int
    mfa_factors: list[Factor]
    step_up_minutes: int
    mfa_trusted_device_days: int
    working_day_hours: Qty  # hours in the company's working day (T10: day-rated resources, durations)
    version: int


class SettingsPatch(StrictModel):
    """Change security settings (merge patch). IPC certification is never self-approved."""

    sod_mode: Literal["STRICT", "SELF_APPROVE"] | None = None
    mfa_required: bool | None = None
    session_idle_minutes: Annotated[int, Field(ge=5, le=720)] | None = None
    session_absolute_hours: Annotated[int, Field(ge=1, le=168)] | None = None
    offline_grace_days: Annotated[int, Field(ge=0, le=14)] | None = None
    mfa_factors: Annotated[list[Factor], Field(max_length=3, default_factory=list)]  # only totp ships now
    step_up_minutes: Annotated[int, Field(ge=5, le=60)] | None = None  # re-check window; can't be off
    mfa_trusted_device_days: Annotated[int, Field(ge=0, le=30)] | None = None  # 0 = ask at every sign-in
    working_day_hours: Qty | None = None  # above 0, at most 24, two decimals


# ---- audit and review -----------------------------------------------------------------------------
class Change(StrictModel):
    """One permission change, written by the database trigger."""

    id: UUID
    at: datetime
    actor_user_id: UUID | None = None
    actor_name: str | None = None
    tbl: str
    op: str
    old_row: dict[str, Any] | None = None
    new_row: dict[str, Any] | None = None


class ChangeList(StrictModel):
    """The permission change log, newest first."""

    items: list[Change]
    next_cursor: str | None = None


class AccessRow(StrictModel):
    """One live source of rights: a role grant, a delegation or an org tier."""

    user_id: UUID
    user_name: str | None = None
    source: Literal["ROLE", "DELEGATION", "TIER"]
    name: str
    scope_kind: str
    scope_id: UUID
    scope_label: str | None = None
    permissions: list[str]
    external: bool = False
    valid_until: datetime | None = None
    expires_soon: bool = False


class AccessReview(StrictModel):
    """Who can do what where: external and expiring grants first."""

    items: list[AccessRow]
    next_cursor: str | None = None


class Capabilities(StrictModel):
    """Your own effective keys here, after access rules. The UI shows and hides from this; the server
    still decides on every request."""

    allowed: list[str]
    step_up: list[str]
    blocked: dict[str, str]
    tier: str | None = None


# ---- seams --------------------------------------------------------------------------------------
class SsoProvider(StrictModel):
    """A company identity provider."""

    id: UUID
    protocol: str
    provider_name: str
    enabled: bool
    verified_domains: list[str]


class SsoInfo(StrictModel):
    """Company sign-in set-up. `available` is false until SSO set-up is built."""

    available: bool
    providers: list[SsoProvider]


class PlanInfo(StrictModel):
    """How the company is hosted and what that plan includes."""

    tier: Literal["SHARED", "SUBDOMAIN", "DEDICATED"]
    company_code: str | None = None
    features: dict[str, bool]


class BillingInfo(StrictModel):
    """Seats in use and left (billing itself comes later)."""

    active_members: int
    seats_available: int
    billing_available: bool = False


class MemberChanged(StrictModel):
    """A member after a change."""

    member: Member


class Done(StrictModel):
    """A removal or withdrawal that went through."""

    deleted: bool | None = None
    withdrawn: bool | None = None


class ProjectMoved(StrictModel):
    """A project after a move."""

    project: ProjectRef


class Candidate(StrictModel):
    """An active member a project administrator can add: name and email only."""

    user_id: UUID
    name: str
    email: str


class CandidateList(StrictModel):
    """At most 20 matches."""

    people: list[Candidate]


class GrantableRole(StrictModel):
    """A role you may give on this project."""

    id: UUID
    key: str
    name: str
    audience: Audience


class GrantableRoleList(StrictModel):
    """Roles you may give here (only roles whose keys you hold on this project)."""

    roles: list[GrantableRole]


# ---- multi-factor sign-in (migration 0014) --------------------------------------------------------
MfaSetting = Literal["OFF", "ALLOWED", "REQUIRED"]
GraceDays = Annotated[int, Field(ge=0, le=90)]


class MfaPolicy(StrictModel):
    """An MFA rule for the company, a branch, a role or one person. The most specific one wins."""

    id: UUID
    target_kind: Literal["ORG", "UNIT", "ROLE", "USER"]
    target_id: UUID
    target_name: str | None = None
    setting: MfaSetting
    grace_days: int
    created_by: UUID
    created_at: datetime
    version: int


class MfaPolicyList(StrictModel):
    """MFA rules."""

    items: list[MfaPolicy]
    next_cursor: str | None = None


class MfaPolicyCreate(StrictModel):
    """A new MFA rule. For the whole company leave target_id out. One rule per target."""

    target_kind: Literal["ORG", "UNIT", "ROLE", "USER"]
    target_id: UUID | None = None
    setting: MfaSetting
    grace_days: GraceDays = 7

    @model_validator(mode="after")
    def _target(self) -> MfaPolicyCreate:
        if (self.target_kind == "ORG") != (self.target_id is None):
            raise ValueError("target_id is needed for a branch, role or person, and not for the company")
        return self


class MfaPolicyPatch(StrictModel):
    """Change an MFA rule's setting or grace days (merge patch)."""

    setting: MfaSetting | None = None
    grace_days: GraceDays | None = None


class MfaException(StrictModel):
    """One person excused from a Required rule until expires_at."""

    id: UUID
    user_id: UUID
    user_name: str | None = None
    reason: str
    granted_by: UUID
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    version: int


class MfaExceptionList(StrictModel):
    """MFA exceptions, live first."""

    items: list[MfaException]
    next_cursor: str | None = None


class MfaExceptionCreate(StrictModel):
    """Excuse one person for up to 30 days. Never possible for Owners, Admins or approvers."""

    user_id: UUID
    days: Annotated[int, Field(ge=1, le=30)]
    reason: ReasonText


class MfaRecovery(StrictModel):
    """A lost-factor reset: approved by a second Owner, or by a support identity check."""

    id: UUID
    user_id: UUID
    method: Literal["SECOND_OWNER", "SUPPORT_CHECK"]
    reason: str
    evidence_ref: str | None = None
    status: Literal["PENDING", "APPROVED", "CANCELLED", "DONE"]
    requested_by: UUID
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    created_at: datetime
    version: int


class SupportCheckVerify(StrictModel):
    """Shasmi support confirms they checked the person's identity on this ticket."""

    evidence_ref: Annotated[str, Field(min_length=3, max_length=200)]


class SupportAccess(StrictModel):
    """Whether Shasmi support can come into the company now (for the banner every member sees)."""

    active: bool
    scope: Literal["READ", "READ_WRITE"] | None = None
    reason: str | None = None
    expires_at: datetime | None = None


class AuditEvent(StrictModel):
    """One audit trail entry: who did what, when (support visits show as SUPPORT)."""

    id: UUID
    at: datetime
    actor_kind: Literal["USER", "WORKER", "AI", "SUPPORT", "SYSTEM"]
    actor_user_id: UUID | None = None
    actor_name: str | None = None
    action: str
    subject_type: str | None = None
    subject_id: UUID | None = None
    detail: dict[str, Any] = Field(default_factory=dict)


class AuditEventList(StrictModel):
    """Audit trail entries, newest first."""

    items: list[AuditEvent]
    next_cursor: str | None = None


class AuditFilter(PageQuery):
    """Narrow the audit trail: by person, kind of actor, action prefix (like "boq.") and time."""

    limit: Annotated[int, Field(ge=1, le=200)] = 50

    actor_user_id: UUID | None = None
    actor_kind: Literal["USER", "WORKER", "AI", "SUPPORT", "SYSTEM"] | None = None
    action: Annotated[str | None, Field(max_length=80, pattern=r"^[a-z0-9_.]+$")] = None
    since: datetime | None = None
    until: datetime | None = None


class MfaRecoveryList(StrictModel):
    """Lost-factor resets, newest first."""

    items: list[MfaRecovery]
    next_cursor: str | None = None


class MfaRecoveryCreate(StrictModel):
    """Reset someone's lost factor. Never by email alone: an Owner other than them approves it now
    (SECOND_OWNER), or support checks their identity first (SUPPORT_CHECK, with the ticket reference)."""

    user_id: UUID
    method: Literal["SECOND_OWNER", "SUPPORT_CHECK"]
    reason: ReasonText
    evidence_ref: Annotated[str, Field(min_length=3, max_length=200)] | None = None


class MfaStatus(StrictModel):
    """What the company's MFA rules mean for one person right now."""

    user_id: UUID
    setting: MfaSetting
    source: Literal["floor", "USER", "ROLE", "UNIT", "ORG", "default"]
    floor: bool  # Owner, Admin or approver: always required, no exceptions
    enforced: bool  # a second factor is needed now (grace over, no live exception)
    rule_id: UUID | None = None
    grace_until: datetime | None = None
    exception_until: datetime | None = None
    factors: list[Factor]
    aal: Literal["aal1", "aal2"] | None = None  # the caller's own session (me/mfa only)
    recent_proof: bool | None = None  # entered a code inside the re-check window (me/mfa only)
    step_up_minutes: int = 15  # the company's re-check window for admin and approval changes
    trusted_device: bool | None = None  # this sign-in is on a trusted device (me/mfa only)
