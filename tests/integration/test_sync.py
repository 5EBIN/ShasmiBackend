"""Sync on real Postgres: checkout lease, upload replay, receipts forever, quarantine (ADR 0004, S1, A4)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from sqlalchemy import text

from shasmi.adapters.sync import repo
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.bus import CommandBus
from shasmi.platform.envelope import Command
from shasmi.platform.uow import Caller, Runtime, transaction
from shasmi.ports.fakes import FakeClock
from shasmi.sync import checkout
from shasmi.sync.package import export_package
from shasmi.sync.replay import upload

from .conftest import World, caller
from .test_bus import rename

PERM = "variation.raise"
BUS = CommandBus()
BUS.register("project.rename", 1, permission=PERM, handler=rename)
NOW = datetime(2026, 12, 23, 8, 0, tzinfo=UTC)


class Dev:
    """A desktop-lite device with its key."""

    def __init__(self, world: World, user: str) -> None:
        self.id = uuid.uuid4()
        self.key = Ed25519PrivateKey.generate()
        self.user = user
        pub = self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        world.sql(
            "INSERT INTO devices (id, org_id, user_id, public_key, last_online_at, grace_until) "
            "VALUES (:id, :o, :u, :k, :now, :g)",
            id=self.id, o=world.org, u=world.users[user], k=pub, now=NOW, g=NOW + timedelta(days=14),
        )  # fmt: skip

    def caller(self, world: World) -> Caller:
        return caller(world, self.user, device_id=self.id, device_registered=True)


@pytest.fixture
def env(world: World) -> tuple[World, uuid.UUID, Dev]:
    world.user("qs")
    world.user("other")
    world.user("online")
    world.role("RAISE", PERM, checkout.PERMISSION)
    world.role("EDIT_ONLY", PERM)
    p = world.project("S1")
    world.grant("qs", "RAISE", "PROJECT", p)
    world.grant("other", "RAISE", "PROJECT", p)
    world.grant("online", "EDIT_ONLY", "PROJECT", p)
    return world, p, Dev(world, "qs")


def commands(
    w: World, p: uuid.UUID, d: Dev, names: list[str], start: int = 1, version: int = 1
) -> list[Command]:
    return [
        Command(type="project.rename", version=1, client_command_id=uuid.uuid4(), org_id=w.org, project_id=p,
                expected_version=version + i, base_rev=0, origin_device_id=d.id, local_seq=start + i,
                issued_at=NOW, payload={"name": n})
        for i, n in enumerate(names)
    ]  # fmt: skip


def package(
    w: World, p: uuid.UUID, d: Dev, lease: uuid.UUID, cmds: list[Command], prev: str | None = None
) -> bytes:
    header: dict[str, object] = {
        "format_version": 1, "schema_version": "0.6", "engine_version": "1.0.0", "app_version": "1.0.0",
        "command_schema_version": 1, "org_id": w.org, "project_id": p, "device_id": d.id,
        "user_id": w.users[d.user], "package_id": uuid.uuid4(), "checkout_id": lease, "base_rev": 0,
        "prev_package_sha256": prev, "device_chain_head": "00" * 32, "created_at_device": NOW,
    }  # fmt: skip
    return export_package(cmds, d.key, header)[0]


def project(w: World, p: uuid.UUID) -> tuple[str, int]:
    with w.admin.connect() as c:
        r = c.execute(text("SELECT name, version FROM shasmi.projects WHERE id = :p"), {"p": p}).one()
    return r.name, r.version


def take(rt: Runtime, w: World, p: uuid.UUID, d: Dev) -> checkout.Lease:
    return checkout.acquire(rt, d.caller(w), checkout.CheckoutRequest(p, d.id))


def test_one_live_lease_per_project(rt: Runtime, env: tuple[World, uuid.UUID, Dev], clock: FakeClock) -> None:
    w, p, d = env
    lease = take(rt, w, p, d)
    assert lease.base_versions == {str(p): 1}
    assert lease.lease_expires_at == NOW + timedelta(days=14)  # capped by grace
    other = Dev(w, "other")
    with pytest.raises(ShasmiError) as e:
        take(rt, w, p, other)
    assert e.value.problem_type is ProblemType.CONFLICT_LOCKED
    checkout.release(rt, d.caller(w), checkout_id=lease.id, device_id=d.id)
    assert take(rt, w, p, other).device_id == other.id


def test_lapsed_lease_is_taken_over(rt: Runtime, env: tuple[World, uuid.UUID, Dev], clock: FakeClock) -> None:
    w, p, d = env
    checkout.acquire(rt, d.caller(w), checkout.CheckoutRequest(p, d.id, ttl=timedelta(hours=1)))
    clock.advance(timedelta(hours=2))
    assert take(rt, w, p, Dev(w, "other")).project_id == p


def test_lease_needs_permission_and_own_device(rt: Runtime, env: tuple[World, uuid.UUID, Dev]) -> None:
    w, p, d = env
    w.user("viewer")
    with pytest.raises(ShasmiError) as e:
        checkout.acquire(rt, caller(w, "viewer", device_id=d.id), checkout.CheckoutRequest(p, d.id))
    assert e.value.problem_type is ProblemType.NOT_FOUND  # no grant: the project is hidden, not refused
    online = Dev(w, "online")
    with pytest.raises(ShasmiError) as e:  # can edit online, but holds no sync.checkout
        checkout.acquire(rt, online.caller(w), checkout.CheckoutRequest(p, online.id))
    assert e.value.problem_type is ProblemType.AUTHZ_DENIED
    with pytest.raises(ShasmiError) as e:
        checkout.acquire(rt, caller(w, "other"), checkout.CheckoutRequest(p, d.id))
    assert e.value.title == "Unknown device"


def test_upload_applies_and_replays_forever(
    rt: Runtime, env: tuple[World, uuid.UUID, Dev], clock: FakeClock
) -> None:
    w, p, d = env
    lease = take(rt, w, p, d)
    data = package(w, p, d, lease.id, commands(w, p, d, ["A", "B"]))
    first = upload(rt, d.caller(w), BUS, data)
    assert [r.outcome for r in first.receipts] == ["APPLIED", "APPLIED"]
    assert project(w, p) == ("B", 3)
    clock.advance(timedelta(days=3))  # idempotency keys are gone; receipts are not
    again = upload(rt, d.caller(w), BUS, data)
    assert again.receipts == first.receipts
    assert project(w, p) == ("B", 3)
    with w.admin.connect() as c:
        seq = c.execute(text("SELECT last_acked_seq FROM shasmi.devices WHERE id = :d"), {"d": d.id}).scalar()
    assert seq == 2


def test_cloud_edit_wins_and_conflict_is_quarantined(rt: Runtime, env: tuple[World, uuid.UUID, Dev]) -> None:
    """Probe S1: cloud v1->2 and desktop v1->2 gives 409 on upload, never an overwrite."""
    w, p, d = env
    lease = take(rt, w, p, d)
    online = commands(w, p, d, ["Cloud"])[0].model_copy(update={"origin_device_id": None, "local_seq": None})
    BUS.dispatch(rt, caller(w, "other"), online)
    data = package(w, p, d, lease.id, commands(w, p, d, ["Desk1", "Desk2"]))
    res = upload(rt, d.caller(w), BUS, data)
    assert [r.outcome for r in res.receipts] == ["CONFLICT", "CONFLICT"]
    assert res.receipts[0].result["reason"] == "conflict/stale-version"
    assert res.receipts[1].result["reason"] == "after_conflict"
    assert project(w, p) == ("Cloud", 2)
    rows = transaction(rt, d.caller(w), lambda u: repo.quarantine_list(u.session, w.org, d.id))
    assert len(rows) == 2


def test_expired_lease_quarantines_everything(
    rt: Runtime, env: tuple[World, uuid.UUID, Dev], clock: FakeClock
) -> None:
    w, p, d = env
    lease = checkout.acquire(rt, d.caller(w), checkout.CheckoutRequest(p, d.id, ttl=timedelta(hours=1)))
    clock.advance(timedelta(hours=2))
    res = upload(rt, d.caller(w), BUS, package(w, p, d, lease.id, commands(w, p, d, ["X"])))
    assert [(r.outcome, r.result["reason"]) for r in res.receipts] == [("CONFLICT", "lease_expired")]
    assert project(w, p) == ("S1", 1)


def test_gap_and_binding_refused(rt: Runtime, env: tuple[World, uuid.UUID, Dev]) -> None:
    w, p, d = env
    lease = take(rt, w, p, d)
    with pytest.raises(ShasmiError, match="Sync package rejected") as e:
        upload(rt, d.caller(w), BUS, package(w, p, d, lease.id, commands(w, p, d, ["X"], start=5)))
    assert e.value.detail is not None and e.value.detail.startswith("gap")
    other = Dev(w, "other")  # someone else's device signs a package naming qs's device: key mismatch
    forged = package(w, p, d, lease.id, commands(w, p, d, ["X"]))
    with pytest.raises(ShasmiError):
        upload(rt, other.caller(w), BUS, forged)


def test_revoked_device_cannot_upload(rt: Runtime, env: tuple[World, uuid.UUID, Dev]) -> None:
    w, p, d = env
    lease = take(rt, w, p, d)
    w.sql("UPDATE devices SET revoked_at = :t WHERE id = :d", t=NOW, d=d.id)
    with pytest.raises(ShasmiError) as e:
        upload(rt, d.caller(w), BUS, package(w, p, d, lease.id, commands(w, p, d, ["X"])))
    assert e.value.problem_type is ProblemType.AUTHN_REQUIRED


def test_receipt_commits_with_the_command(
    rt: Runtime, env: tuple[World, uuid.UUID, Dev], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Crash window: if writing the receipt fails, the command rolls back too; the retry applies it once."""
    w, p, d = env
    lease = take(rt, w, p, d)
    data = package(w, p, d, lease.id, commands(w, p, d, ["A"]))

    def crash(*_: object) -> None:
        raise RuntimeError("worker died between handler and receipt")

    with monkeypatch.context() as m:
        m.setattr(repo, "device_ack", crash)
        with pytest.raises(RuntimeError):
            upload(rt, d.caller(w), BUS, data)
    assert project(w, p) == ("S1", 1)  # nothing applied without its receipt
    with w.admin.connect() as c:
        n = c.execute(
            text("SELECT count(*) FROM shasmi.sync_receipts WHERE device_id = :d"), {"d": d.id}
        ).scalar()
    assert n == 0
    res = upload(rt, d.caller(w), BUS, data)
    assert [r.outcome for r in res.receipts] == ["APPLIED"]
    assert project(w, p) == ("A", 2)
    assert upload(rt, d.caller(w), BUS, data).receipts == res.receipts


def test_packages_must_chain(rt: Runtime, env: tuple[World, uuid.UUID, Dev]) -> None:
    """B3: a package names the last one the cloud finished; re-sending is fine, skipping is not."""
    w, p, d = env
    lease = take(rt, w, p, d)
    data = package(w, p, d, lease.id, commands(w, p, d, ["A"]))
    first = upload(rt, d.caller(w), BUS, data)
    assert upload(rt, d.caller(w), BUS, data).receipts == first.receipts  # same package again
    stray = package(w, p, d, lease.id, commands(w, p, d, ["B"], start=2, version=2))  # prev missing
    with pytest.raises(ShasmiError) as e:
        upload(rt, d.caller(w), BUS, stray)
    assert e.value.detail == "prev_package_sha256 does not match the cloud"
    nxt = package(w, p, d, lease.id, commands(w, p, d, ["B"], start=2, version=2), prev=first.package_sha256)
    assert [r.outcome for r in upload(rt, d.caller(w), BUS, nxt).receipts] == ["APPLIED"]
    assert project(w, p) == ("B", 3)
