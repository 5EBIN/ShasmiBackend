"""MFA admin commands and the status read: rules, exceptions and lost-factor resets (migration 0014).

Rules and exceptions use org.policies.manage; resets use org.members.manage. Every one is CRITICAL, so
it needs aal2 and a proof in the last 15 minutes (platform.authz.decide). The floor (Owners, Admins,
approvers) is never lowered: exceptions for them are refused here, and resolve() ignores them anyway.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

from shasmi.adapters.db import admin_repo, authz_repo, mfa_repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.modules import _kit
from shasmi.modules.admin import schemas as w
from shasmi.modules.admin.commands import _bad, _missing, _no, _online
from shasmi.platform.authz.decide import Decision
from shasmi.platform.authz.mfa import (
    MfaOrg,
    MfaRequirement,
    is_floor,
    proof_is_recent,
    resolve,
    subject_from_grants,
)
from shasmi.platform.authz.tiers import can_manage_tier
from shasmi.platform.bus import CommandResult, expect_version
from shasmi.platform.envelope import ActorKind, Command, Event
from shasmi.platform.ids import new_id
from shasmi.platform.uow import UnitOfWork

__all__ = ["COMMANDS", "status_for", "status_out"]


def _factors(uow: UnitOfWork) -> list[str]:
    row = admin_repo.settings_get(uow.session, uow.caller.org_id)
    return list(row["mfa_factors"]) if row else ["totp"]


def status_for(uow: UnitOfWork, user: UUID) -> MfaRequirement:
    """The resolved MFA rule for any member (the admin preview)."""
    s, org = uow.session, uow.caller.org_id
    m = authz_repo.load_membership(s, org, user)
    if m is None:
        raise _missing()
    joined, required, minutes = authz_repo.load_mfa_member(s, org, user)
    subject = subject_from_grants(user, m[0], authz_repo.load_grants(s, org, user, uow.now()), joined)
    return resolve(
        authz_repo.load_mfa_rules(s, org),
        authz_repo.load_mfa_exceptions(s, org, user, uow.now()),
        subject,
        MfaOrg(org, required, minutes),
    )


def status_out(uow: UnitOfWork, user: UUID, req: MfaRequirement, *, own: bool) -> w.MfaStatus:
    """The wire form; `own` adds the caller's session level and whether their last proof is recent."""
    now, c = uow.now(), uow.caller
    return w.MfaStatus(
        user_id=user,
        setting=req.setting,
        source=req.source,
        floor=req.floor,
        enforced=req.enforced(now),
        rule_id=req.rule_id,
        grace_until=req.grace_until,
        exception_until=req.exception_until if req.exception_until and req.exception_until > now else None,
        factors=_factors(uow),
        aal=c.aal if own else None,
        recent_proof=proof_is_recent(c.factor_verified_at, now, req.step_up_window) if own else None,
        step_up_minutes=int(req.step_up_window.total_seconds() // 60),
        trusted_device=c.mfa_trusted if own else None,
    )


# ---- rules ----------------------------------------------------------------------------------------
# registry-allow-duplicate: same lock-and-version step as access rules, on mfa_policies
def _policy(uow: UnitOfWork, cmd: Command) -> dict[str, Any]:
    row = mfa_repo.policy_get(uow.session, uow.caller.org_id, _kit.uuid_of(cmd, "policy_id"), lock=True)
    if row is None:
        raise _missing()
    expect_version(int(row["version"]), cmd.expected_version)
    return row


def _policy_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.MfaPolicyCreate, cmd)
    s, org = uow.session, uow.caller.org_id
    target = p.target_id or org
    if not mfa_repo.target_exists(s, org, p.target_kind, target):
        raise _bad("No such branch, role or member here")
    pid = new_id()
    row = {"id": pid, "org": org, "target_kind": p.target_kind, "target_id": target, "setting": p.setting,
           "grace_days": p.grace_days, "created_by": uow.caller.user_id, "created_at": uow.now()}  # fmt: skip
    if not mfa_repo.policy_insert(s, row):
        raise ShasmiError(
            ProblemType.CONFLICT_LOCKED, "This target already has an MFA rule", "change that one"
        )
    out = mfa_repo.policy_get(s, org, pid)
    return CommandResult(_kit.dump(w.MfaPolicy, out or {}), 201, "mfa_policy", pid, {"setting": p.setting})


def _policy_update(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.MfaPolicyPatch, cmd)
    row = _policy(uow, cmd)
    changed = p.model_dump(exclude_unset=True)
    if any(v is None for v in changed.values()):
        raise _bad("Setting and grace days can't be cleared")
    v = row | changed
    s, org = uow.session, uow.caller.org_id
    mfa_repo.policy_update(s, org, row["id"], v)
    out = mfa_repo.policy_get(s, org, row["id"])
    return CommandResult(_kit.dump(w.MfaPolicy, out or {}), 200, "mfa_policy", row["id"], changed)


# registry-allow-duplicate: same tombstone step as access rules, on mfa_policies
def _policy_delete(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    row = _policy(uow, cmd)
    mfa_repo.policy_tombstone(uow.session, uow.caller.org_id, row["id"], uow.now())
    return CommandResult({"deleted": True}, 200, "mfa_policy", row["id"], {"target_kind": row["target_kind"]})


# ---- exceptions -----------------------------------------------------------------------------------
def _exception_create(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    p = _kit.parse(w.MfaExceptionCreate, cmd)
    s, org, me = uow.session, uow.caller.org_id, uow.caller.user_id
    if p.user_id == me:
        raise _no("You can't excuse yourself from MFA")
    m = authz_repo.load_membership(s, org, p.user_id)
    if m is None:
        raise _missing()
    joined = authz_repo.load_mfa_member(s, org, p.user_id)[0]
    if is_floor(
        subject_from_grants(p.user_id, m[0], authz_repo.load_grants(s, org, p.user_id, uow.now()), joined)
    ):
        raise _no("Owners, Admins and approvers always need MFA", "no exception can lower that")
    eid, now = new_id(), uow.now()
    mfa_repo.exception_insert(
        s, {"id": eid, "org": org, "user_id": p.user_id, "reason": p.reason, "granted_by": me,
            "created_at": now, "expires_at": now + timedelta(days=p.days)},
    )  # fmt: skip
    out = mfa_repo.exception_get(s, org, eid, uow.now())
    detail = {"user_id": str(p.user_id), "days": p.days, "reason": p.reason}
    return CommandResult(_kit.dump(w.MfaException, out or {}), 201, "mfa_exception", eid, detail)


def _exception_revoke(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    _online(uow)
    s, org, eid = uow.session, uow.caller.org_id, _kit.uuid_of(cmd, "exception_id")
    if mfa_repo.exception_get(s, org, eid, uow.now()) is None:
        raise _missing()
    if not mfa_repo.exception_revoke(s, org, eid, uow.caller.user_id, uow.now()):
        raise ShasmiError(ProblemType.CONFLICT_LOCKED, "This exception has already ended")
    out = mfa_repo.exception_get(s, org, eid, uow.now())
    return CommandResult(_kit.dump(w.MfaException, out or {}), 200, "mfa_exception", eid)


# ---- lost-factor resets ---------------------------------------------------------------------------
def _recovery(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    """A second Owner approves now (then the ops worker removes the factor from the outbox event), or a
    support identity check is recorded as pending for Shasmi support to finish. Never email alone."""
    _online(uow)
    p = _kit.parse(w.MfaRecoveryCreate, cmd)
    s, org, me = uow.session, uow.caller.org_id, uow.caller.user_id
    if p.user_id == me:
        raise _no("Someone else has to reset your factor", "a second Owner, or Shasmi support")
    m = admin_repo.member_get(s, org, p.user_id)
    if m is None:
        raise _missing()
    if not can_manage_tier(uow.tier, m["tier"]):
        raise _no("Only an Owner can reset an Owner's factor")
    second_owner = p.method == "SECOND_OWNER"
    if second_owner and uow.tier != "OWNER":
        raise _no("Only an Owner can approve a reset", "or ask Shasmi support for an identity check")
    if not second_owner and p.evidence_ref is None:
        raise _bad("Give the support ticket for the identity check")
    rid, now = new_id(), uow.now()
    row = mfa_repo.recovery_insert(
        s, {"id": rid, "org": org, "user_id": p.user_id, "method": p.method, "reason": p.reason,
            "evidence_ref": p.evidence_ref, "status": "APPROVED" if second_owner else "PENDING",
            "requested_by": me, "approved_by": me if second_owner else None,
            "approved_at": now if second_owner else None, "created_at": now},
    )  # fmt: skip
    if second_owner:
        _reset_approved(uow, cmd, rid, p.user_id)
    detail = {"user_id": str(p.user_id), "method": p.method, "reason": p.reason}
    return CommandResult(_kit.dump(w.MfaRecovery, row or {}), 201, "mfa_recovery", rid, detail)


def _reset_approved(uow: UnitOfWork, cmd: Command, rid: UUID, user: UUID) -> None:
    """Outbox event for the ops worker that removes the lost factor (Supabase admin API seam)."""
    payload = {"request_id": str(rid), "user_id": str(user)}
    uow.emit(
        Event(
            topic="identity.mfa_reset_approved",
            org_id=uow.caller.org_id,
            caused_by=cmd.client_command_id,
            payload=payload,
        )
    )


def _support_verify(uow: UnitOfWork, cmd: Command, d: Decision) -> CommandResult:
    """Shasmi support finishes a pending identity check (only a support session, with its code)."""
    _online(uow)
    if uow.caller.kind is not ActorKind.SUPPORT or uow.caller.aal != "aal2":
        raise _no("Only Shasmi support finishes an identity check")
    p = _kit.parse(w.SupportCheckVerify, cmd)
    rid = _kit.uuid_of(cmd, "recovery_id")
    row = mfa_repo.recovery_support_approve(
        uow.session, uow.caller.org_id, rid, uow.caller.user_id, uow.now()
    )
    if row is None:
        raise _missing()
    _reset_approved(uow, cmd, rid, row["user_id"])
    detail = {"user_id": str(row["user_id"]), "ticket": p.evidence_ref}
    return CommandResult(_kit.dump(w.MfaRecovery, row), 200, "mfa_recovery", rid, detail)


COMMANDS: tuple[tuple[str, str, Any], ...] = (  # registered by modules.registry
    ("admin.mfa.policy.create", "org.policies.manage", _policy_create),
    ("admin.mfa.policy.update", "org.policies.manage", _policy_update),
    ("admin.mfa.policy.delete", "org.policies.manage", _policy_delete),
    ("admin.mfa.exception.create", "org.policies.manage", _exception_create),
    ("admin.mfa.exception.revoke", "org.policies.manage", _exception_revoke),
    ("admin.mfa.recovery.create", "org.members.manage", _recovery),
    ("admin.mfa.recovery.support_verify", "support.identity.verify", _support_verify),
)
