"""Command bus: every write goes through dispatch() (AGENTS invariant 4).

One transaction: authorize -> idempotency -> handler (inputs, engine outputs, change rows) -> audit event
-> idempotency response -> commit. The handler never commits. Retries on serialization failure rerun
the whole command with the same key.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform import idempotency
from shasmi.platform.audit import AuditEntry
from shasmi.platform.authz.catalogue import PERMISSIONS
from shasmi.platform.authz.decide import Decision
from shasmi.platform.authz.grants import Resource
from shasmi.platform.envelope import Command
from shasmi.platform.uow import Caller, Runtime, UnitOfWork, transaction

__all__ = [
    "AfterApply",
    "CommandBus",
    "CommandResult",
    "DispatchOptions",
    "Handler",
    "IdempotentRequest",
    "Outcome",
    "expect_version",
]


@dataclass(frozen=True, slots=True)
class CommandResult:
    """What a handler returns: the response body (changed rows only) and what the audit event names."""

    body: Mapping[str, Any]
    status_code: int = 200
    subject_type: str | None = None
    subject_id: UUID | None = None
    audit_detail: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Outcome:
    """dispatch() result; `replayed` is True when an Idempotency-Key matched a stored response."""

    status_code: int
    body: Any
    replayed: bool = False


@dataclass(frozen=True, slots=True)
class IdempotentRequest:
    """The Idempotency-Key header and the hash of the request it came with."""

    key: str
    request_hash: bytes


Handler = Callable[[UnitOfWork, Command, Decision], CommandResult]
AfterApply = Callable[[UnitOfWork, "Outcome"], None]


@dataclass(frozen=True, slots=True)
class DispatchOptions:
    """Per-call extras for dispatch_with().

    `after` runs in the command's own transaction, after the handler, the audit event and the stored
    idempotency response, and before the commit: whatever it writes (a sync receipt, a link row)
    commits or rolls back with the command, so there is no window between the two. It is not called
    when an Idempotency-Key replays a stored response, because nothing is applied then.
    """

    idem: IdempotentRequest | None = None
    after: AfterApply | None = None


ResourceOf = Callable[[UnitOfWork, Command], Resource]


def expect_version(current: int, expected: int | None) -> None:
    """Optimistic lock: 409 conflict/stale-version when the client edited an older version."""
    if expected is None:
        raise ShasmiError(ProblemType.VALIDATION, "expected_version is required")
    if current != expected:
        raise ShasmiError(
            ProblemType.CONFLICT_STALE_VERSION, "Someone else changed this", f"now at version {current}"
        )


def _default_resource(uow: UnitOfWork, cmd: Command) -> Resource:
    return uow.project(cmd.project_id) if cmd.project_id else Resource(cmd.org_id)


@dataclass(frozen=True, slots=True)
class _Reg:
    permission: str
    handler: Handler
    resource: ResourceOf


class CommandBus:
    """Registry of command handlers keyed by (type, version)."""

    def __init__(self) -> None:
        self._regs: dict[tuple[str, int], _Reg] = {}

    def register(
        self,
        type_: str,
        version: int,
        *,
        permission: str,
        handler: Handler,
        resource: ResourceOf | None = None,
    ) -> None:
        """Add a handler. `permission` must be in the catalogue; `resource` defaults to the project."""
        if permission not in PERMISSIONS:
            raise ValueError(f"unknown permission {permission!r}")
        if (type_, version) in self._regs:
            raise ValueError(f"{type_} v{version} is already registered")
        self._regs[(type_, version)] = _Reg(permission, handler, resource or _default_resource)

    def registered(self) -> dict[tuple[str, int], str]:
        """(type, version) -> permission, for the registry and contract tests."""
        return {k: r.permission for k, r in self._regs.items()}

    def dispatch(
        self, rt: Runtime, caller: Caller, cmd: Command, idem: IdempotentRequest | None = None
    ) -> Outcome:
        """Run one command in one transaction and commit before returning."""
        return self.dispatch_with(rt, caller, cmd, DispatchOptions(idem=idem))

    def dispatch_with(self, rt: Runtime, caller: Caller, cmd: Command, opts: DispatchOptions) -> Outcome:
        """dispatch() with options (idempotency key, after-apply hook in the same transaction)."""
        idem = opts.idem
        reg = self._regs.get((cmd.type, cmd.version))
        if reg is None:
            raise ShasmiError(ProblemType.VALIDATION, "Unknown command", f"{cmd.type} v{cmd.version}")
        if cmd.org_id != caller.org_id:
            raise ShasmiError(ProblemType.AUTHZ_DENIED, "Command for another organisation")

        def run(uow: UnitOfWork) -> Outcome:
            decision = uow.require(reg.permission, reg.resource(uow, cmd), write=True)
            if idem is not None:
                replay = idempotency.begin(uow, idem.key, idem.request_hash)
                if replay is not None:
                    return Outcome(replay.status_code, replay.body, replayed=True)
            result = reg.handler(uow, cmd, decision)
            uow.audit(
                AuditEntry(
                    action=reg.permission,
                    actor_kind=caller.kind,
                    actor_user_id=caller.user_id,
                    subject_type=result.subject_type,
                    subject_id=result.subject_id,
                    detail={
                        "command": cmd.type,
                        "version": cmd.version,
                        "client_command_id": cmd.client_command_id,
                    }
                    | dict(result.audit_detail),
                    ip=str(caller.client_ip) if caller.client_ip else None,
                )
            )
            body: Any = result.body
            if idem is not None:
                body = idempotency.finish(uow, idem.key, result.status_code, result.body)
            outcome = Outcome(result.status_code, body)
            if opts.after is not None:
                opts.after(uow, outcome)
            return outcome

        return transaction(rt, caller, run, commit=True)  # commits before the response is built
