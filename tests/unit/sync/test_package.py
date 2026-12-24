"""The .shasmi package: exporter round trip, signature, seq range, caps (ADR 0004; SM1-SM5)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import uuid
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from hypothesis import given, settings
from hypothesis import strategies as st

from shasmi.core.canon import canon_json
from shasmi.core.problems import ShasmiError
from shasmi.platform.envelope import Command
from shasmi.sync.package import Manifest, export_package, package_sha256, read_package

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests/fixtures/shasmi/manifest_v1.json"
SCHEMA = ROOT / "docs/sync/manifest.schema.json"
ORG, PROJECT, DEVICE, USER = (uuid.UUID(int=i) for i in (10, 11, 12, 13))
SEED = bytes(range(32))  # fixed test key so the fixture is reproducible


def key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(SEED)


def pub(k: Ed25519PrivateKey | None = None) -> bytes:
    return (k or key()).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def header(**kw: object) -> dict[str, object]:
    return {
        "format_version": 1, "schema_version": "0.6", "engine_version": "1.0.0", "app_version": "1.0.0",
        "command_schema_version": 1, "org_id": ORG, "project_id": PROJECT, "device_id": DEVICE,
        "user_id": USER, "package_id": uuid.UUID(int=14), "checkout_id": uuid.UUID(int=15), "base_rev": 10,
        "prev_package_sha256": None, "device_chain_head": "ab" * 32,
        "attachments": [{"id": uuid.UUID(int=16), "sha256": "77" * 32, "size": 1024}],
        "displayed_totals": {"net": "41220450.00"},
        "created_at_device": datetime(2026, 12, 24, 12, 0, tzinfo=UTC),
    } | kw  # fmt: skip


def cmds(n: int, start: int = 1, **kw: object) -> list[Command]:
    base: dict[str, object] = {
        "type": "boq.item.update", "version": 1, "org_id": ORG, "project_id": PROJECT,
        "origin_device_id": DEVICE, "base_rev": 10, "expected_version": 1,
    }  # fmt: skip
    return [
        Command(
            **(base | {"client_command_id": uuid.UUID(int=1000 + start + i), "local_seq": start + i,
                       "issued_at": datetime(2026, 12, 24, 12, i % 60, tzinfo=UTC),
                       "payload": {"rate": Decimal("12.50"), "n": i}} | kw)  # type: ignore[arg-type]
        )
        for i in range(n)
    ]  # fmt: skip


def test_round_trip() -> None:
    data, m = export_package(cmds(3), key(), header())
    pkg = read_package(data, pub())
    assert pkg.manifest == m
    assert (m.local_seq_from, m.local_seq_to, m.ops_count) == (1, 3, 3)
    assert [c.local_seq for c in pkg.commands] == [1, 2, 3]
    assert pkg.commands[0].payload["rate"] == "12.5"  # canonical decimal string on the wire
    assert pkg.sha256 == package_sha256(m)
    assert export_package(cmds(3), key(), header())[0] == data  # stable bytes


@settings(max_examples=25, deadline=None)
@given(n=st.integers(1, 30), start=st.integers(1, 10_000))
def test_round_trip_any_range(n: int, start: int) -> None:
    pkg = read_package(export_package(cmds(n, start), key(), header())[0], pub())
    assert [c.local_seq for c in pkg.commands] == list(range(start, start + n))


def test_wrong_key_rejected() -> None:
    data, _ = export_package(cmds(2), key(), header())
    with pytest.raises(ShasmiError, match="Sync package rejected"):
        read_package(data, pub(Ed25519PrivateKey.generate()))


def _rezip(data: bytes, **replace: bytes) -> bytes:
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n in src.namelist():
            z.writestr(n, replace.get(n.split(".")[0], src.read(n)))
    return out.getvalue()


def test_tampered_ops_rejected() -> None:
    data, _ = export_package(cmds(2), key(), header())
    ops = zipfile.ZipFile(io.BytesIO(data)).read("ops.jsonl").replace(b'"12.5"', b'"99.5"')
    with pytest.raises(ShasmiError) as e:
        read_package(_rezip(data, ops=ops), pub())
    assert e.value.detail == "ops.jsonl does not match ops_sha256"


def test_tampered_manifest_rejected() -> None:
    data, m = export_package(cmds(2), key(), header())
    forged = canon_json(m.model_dump() | {"base_rev": 99})
    with pytest.raises(ShasmiError) as e:
        read_package(_rezip(data, manifest=forged), pub())
    assert e.value.detail == "signature does not verify"


def test_totals_and_tokens_cannot_ride_along() -> None:
    data, m = export_package(cmds(1), key(), header())
    forged = canon_json(m.model_dump() | {"access_token": "x"})
    with pytest.raises(ShasmiError, match="Sync package rejected"):
        read_package(_rezip(data, manifest=forged), pub())


@pytest.mark.parametrize(
    "bad",
    [
        [*cmds(1, 1), *cmds(1, 3)],  # gap
        cmds(2, 1, project_id=uuid.UUID(int=99)),  # another project
        cmds(2, 1, origin_device_id=uuid.UUID(int=99)),  # another device
        cmds(1, 1) * 2,  # duplicate
    ],
)
def test_exporter_refuses_bad_logs(bad: list[Command]) -> None:
    with pytest.raises(ShasmiError):
        export_package(bad, key(), header())


def test_unknown_command_schema_version() -> None:
    with pytest.raises(ShasmiError, match="Sync package rejected"):
        export_package(cmds(1), key(), header(command_schema_version=2))


@pytest.mark.parametrize("data", [b"", b"not a zip", b"PK\x03\x04garbage"])
def test_not_a_zip(data: bytes) -> None:
    with pytest.raises(ShasmiError):
        read_package(data, pub())


def test_extra_entry_rejected() -> None:
    data, _ = export_package(cmds(1), key(), header())
    buf = io.BytesIO(data)
    with zipfile.ZipFile(buf, "a") as z:
        z.writestr("evil.sh", b"x")
    with pytest.raises(ShasmiError, match="Sync package rejected"):
        read_package(buf.getvalue(), pub())


def test_fixture_matches_exporter_and_passes_gate() -> None:
    """The committed fixture is what the exporter writes, and `sync_gate.py manifest` passes it."""
    _, m = export_package(cmds(3), key(), header())
    body = json.dumps(json.loads(canon_json(m.model_dump())), indent=1, sort_keys=True) + "\n"
    assert FIXTURE.read_text() == body, "fixture is stale: regenerate it (see test body)"
    gate = subprocess.run(
        [sys.executable, "-I", str(ROOT / "tools/gates/sync_gate.py"), "manifest", str(FIXTURE)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert gate.returncode == 0, gate.stdout + gate.stderr


def test_manifest_schema_committed() -> None:
    want = json.dumps(Manifest.model_json_schema(), indent=1, sort_keys=True) + "\n"
    assert SCHEMA.read_text() == want, "manifest schema is stale: regenerate docs/sync/manifest.schema.json"
