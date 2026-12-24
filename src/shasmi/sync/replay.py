"""Cloud side of upload: verify the package, then re-run each command through the command bus (ADR 0004).

Order of checks: the caller's own live device, its key, the org/user/device binding, the package chain
(prev_package_sha256 names the last package the cloud finished, or this is that package again), no seq
gap, a live checkout lease held by this device. The chain moves on only once every command has a receipt.
Then each command, in local_seq order:
  - a stored receipt is returned as is (dedupe forever, A4);
  - otherwise it is dispatched as an offline-authored command (offline context rules apply, A9);
  - a stale version or a missing target is CONFLICT, any other refusal is REJECTED; both go to
    sync_quarantine for the user, and every later command in the package is held back with them,
    because later commands may build on the one that failed. Nothing merges silently.

Atomicity: an APPLIED receipt is written by the bus's after-apply hook, inside the command's own
transaction, so the command and its receipt commit or roll back together. Refusals roll the command back,
so their receipt and quarantine entry go in a transaction of their own. The Idempotency-Key
`sync:<device>:<client_command_id>` still stops two concurrent uploads from running the same command.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal
from uuid import UUID

from shasmi.adapters.sync import repo
from shasmi.core.canon import canon_value
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.bus import CommandBus, DispatchOptions, IdempotentRequest
from shasmi.platform.bus import Outcome as BusOutcome
from shasmi.platform.envelope import Command
from shasmi.platform.idempotency import request_hash
from shasmi.platform.ids import new_id
from shasmi.platform.uow import Caller, Runtime, UnitOfWork, transaction
from shasmi.sync.checkout import live_device
from shasmi.sync.package import Manifest, Package, read_package

__all__ = ["Receipt", "UploadResult", "upload"]

Outcome = Literal["APPLIED", "CONFLICT", "REJECTED"]
_CONFLICTS = frozenset(
    {ProblemType.CONFLICT_STALE_VERSION, ProblemType.CONFLICT_LOCKED, ProblemType.NOT_FOUND}
)


@dataclass(frozen=True, slots=True)
class Receipt:
    """What the cloud did with one uploaded command."""

    client_command_id: UUID
    local_seq: int
    outcome: Outcome
    result: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class UploadResult:
    """Receipts in seq order and the package hash the device chains its next package to."""

    package_sha256: str
    receipts: tuple[Receipt, ...]


def _verify(uow: UnitOfWork, data: bytes) -> tuple[Package, bool]:
    """Read the package with the device's key; returns it and whether its lease is live."""
    c = uow.caller
    if c.device_id is None:
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Upload needs a registered device")
    d = live_device(uow, c.device_id)
    pkg = read_package(data, bytes(d["public_key"]))
    m: Manifest = pkg.manifest
    if (m.org_id, m.user_id, m.device_id) != (c.org_id, c.user_id, c.device_id):
        raise ShasmiError(ProblemType.AUTHZ_DENIED, "Package is bound to another org, user or device")
    last = d["last_package_sha256"]
    if last not in (pkg.sha256, m.prev_package_sha256):  # same package again, or the next one
        raise ShasmiError(
            ProblemType.VALIDATION, "Sync package rejected", "prev_package_sha256 does not match the cloud"
        )
    if m.local_seq_from > int(d["last_acked_seq"]) + 1:
        raise ShasmiError(
            ProblemType.VALIDATION, "Sync package rejected", f"gap: cloud has seq {d['last_acked_seq']}"
        )
    uow.project(m.project_id)  # 404 when the project is gone or hidden
    lease = repo.checkout_get(uow.session, c.org_id, m.checkout_id)
    live = (
        lease is not None
        and lease["device_id"] == m.device_id
        and lease["project_id"] == m.project_id
        and lease["released_at"] is None
        and lease["lease_expires_at"] > uow.now()
    )
    return pkg, live


def _stored(uow: UnitOfWork, device: UUID, cmd: Command) -> Receipt | None:
    r = repo.receipt_get(uow.session, uow.caller.org_id, device, cmd.client_command_id)
    if r is None:
        return None
    return Receipt(r["client_command_id"], int(r["local_seq"]), r["outcome"], r["result"])


@dataclass(frozen=True, slots=True)
class _Upload:
    rt: Runtime
    caller: Caller
    device: UUID


def _write(uow: UnitOfWork, device: UUID, cmd: Command, outcome: Outcome, result: Mapping[str, Any]) -> None:
    """Receipt (and quarantine entry when not applied) plus the device ack, in the given transaction."""
    org, now, seq = uow.caller.org_id, uow.now(), int(cmd.local_seq or 0)
    row = {"org": org, "device": device, "ccid": cmd.client_command_id, "seq": seq,
           "outcome": outcome, "rev": None, "result": dict(result), "at": now}  # fmt: skip
    if repo.receipt_put(uow.session, row):
        if outcome != "APPLIED":
            repo.quarantine_put(
                uow.session,
                {"id": new_id(), "org": org, "device": device, "ccid": cmd.client_command_id,
                 "command": cmd.model_dump(), "reason": str(result.get("reason", outcome)), "at": now},
            )  # fmt: skip
        repo.device_ack(uow.session, org, device, seq)


def _record(up: _Upload, cmd: Command, outcome: Outcome, result: Mapping[str, Any]) -> Receipt:
    """Write a receipt in its own transaction and return what is stored."""

    def run(uow: UnitOfWork) -> Receipt:
        _write(uow, up.device, cmd, outcome, result)
        stored = _stored(uow, up.device, cmd)
        assert stored is not None  # written above or by a concurrent upload
        return stored

    return transaction(up.rt, up.caller, run, commit=True)


def _applied(out: BusOutcome) -> dict[str, Any]:
    body = canon_value({"status": out.status_code, "body": out.body})
    assert isinstance(body, dict)
    return body


def _problem(e: ShasmiError) -> dict[str, Any]:
    return {"reason": e.problem_type.value} | e.problem().to_json()


def upload(rt: Runtime, caller: Caller, bus: CommandBus, data: bytes) -> UploadResult:
    """Apply one `.shasmi` package. Safe to call again with the same package: receipts are returned."""
    pkg, lease_live = transaction(rt, caller, lambda uow: _verify(uow, data))
    device = pkg.manifest.device_id
    up = _Upload(rt, caller, device)
    replay_caller = replace(caller, offline=True, device_registered=True)
    receipts: list[Receipt] = []
    held: str | None = None if lease_live else "lease_expired"
    for cmd in pkg.commands:
        seen = transaction(rt, caller, lambda uow, c=cmd: _stored(uow, device, c))  # type: ignore[misc]
        if seen is not None:
            receipts.append(seen)
            if seen.outcome != "APPLIED" and held is None:
                held = "after_conflict"
            continue
        if held is not None:
            receipts.append(_record(up, cmd, "CONFLICT", {"reason": held}))
            continue
        key = f"sync:{device}:{cmd.client_command_id}"
        idem = IdempotentRequest(key, request_hash("POST", "/v1/sync/replay", cmd.model_dump()))

        def after(uow: UnitOfWork, out: BusOutcome, c: Command = cmd) -> None:
            _write(uow, device, c, "APPLIED", _applied(out))

        opts = DispatchOptions(idem=idem, after=after)
        try:
            out = bus.dispatch_with(rt, replay_caller, cmd, opts)
        except ShasmiError as e:
            if e.problem_type is ProblemType.IDEMPOTENCY_IN_PROGRESS:
                raise  # another upload of this device is replaying the same command right now
            outcome: Outcome = "CONFLICT" if e.problem_type in _CONFLICTS else "REJECTED"
            receipts.append(_record(up, cmd, outcome, _problem(e)))
            held = "after_conflict"
            continue
        if out.replayed:  # applied by an earlier upload whose receipt was never written
            receipts.append(_record(up, cmd, "APPLIED", _applied(out)))
        else:  # `after` wrote this receipt in the command's own transaction
            receipts.append(Receipt(cmd.client_command_id, int(cmd.local_seq or 0), "APPLIED", _applied(out)))
    transaction(
        rt, caller, lambda uow: repo.device_chain(uow.session, caller.org_id, device, pkg.sha256), commit=True
    )
    return UploadResult(pkg.sha256, tuple(receipts))
