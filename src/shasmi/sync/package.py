"""The signed `.shasmi` sync package (ADR 0004 points 1, 7; sync checklist A12, B3, SM1-SM5).

A package is a zip with two entries: `manifest.json` and `ops.jsonl` (one canonical command per line, in
local_seq order). The manifest carries the seq range, the SHA-256 of `ops.jsonl`, the previous package's
hash and the device's audit-chain head; the device signs the canonical manifest (without `signature`)
with its Ed25519 key. Totals in the manifest are display-only: the cloud recomputes every total.
Rows are never shipped, only commands.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from datetime import datetime
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import Field, ValidationError

from shasmi.api.types import StrictModel
from shasmi.core.canon import canon_json
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.envelope import Command

__all__ = [
    "COMMAND_SCHEMA_VERSIONS",
    "FORMAT_VERSION",
    "Attachment",
    "Manifest",
    "Package",
    "Signature",
    "export_package",
    "manifest_bytes",
    "ops_bytes",
    "package_sha256",
    "read_package",
]

FORMAT_VERSION = 1
COMMAND_SCHEMA_VERSIONS = frozenset({1})  # every version a supported installer can emit (A11)
MAX_PACKAGE_BYTES = 32 * 1024 * 1024  # compressed upload
MAX_OPS_BYTES = 256 * 1024 * 1024  # uncompressed ops.jsonl (zip-bomb guard)
MAX_MANIFEST_BYTES = 64 * 1024
MAX_OPS = 50_000
_ENTRIES = ("manifest.json", "ops.jsonl")
_HEX = r"^[0-9a-f]{64}$"


class Attachment(StrictModel):
    """A content-addressed blob the commands refer to; bytes go up separately (resumable upload)."""

    id: UUID
    sha256: str = Field(pattern=_HEX)
    size: int = Field(ge=0)


class Signature(StrictModel):
    """Ed25519 signature over the canonical manifest without this field."""

    alg: Literal["Ed25519"]
    key_id: UUID  # the device id
    value: str = Field(pattern=r"^[0-9a-f]{128}$")


class Manifest(StrictModel):
    """What the cloud checks before it replays a single command (gate SM1-SM5)."""

    format_version: Literal[1]
    schema_version: str = Field(max_length=20)
    engine_version: str = Field(max_length=20)
    app_version: str = Field(max_length=40)
    command_schema_version: int = Field(ge=1)
    org_id: UUID
    project_id: UUID
    device_id: UUID
    user_id: UUID
    package_id: UUID
    checkout_id: UUID
    base_rev: int = Field(ge=0)
    local_seq_from: int = Field(ge=1)
    local_seq_to: int = Field(ge=1)
    ops_count: int = Field(ge=1, le=MAX_OPS)
    ops_sha256: str = Field(pattern=_HEX)
    prev_package_sha256: str | None = Field(pattern=_HEX)
    device_chain_head: str = Field(pattern=_HEX)
    attachments: tuple[Attachment, ...] = ()
    displayed_totals: dict[str, str] = Field(default_factory=dict, max_length=20)  # display-only
    created_at_device: datetime  # laptop clock: never decides a deadline
    signature: Signature | None = None


class Package(StrictModel):
    """A verified package: its manifest, the commands in seq order and its own hash."""

    manifest: Manifest
    commands: tuple[Command, ...]
    sha256: str


def _bad(detail: str) -> ShasmiError:
    return ShasmiError(ProblemType.VALIDATION, "Sync package rejected", detail)


def ops_bytes(commands: tuple[Command, ...] | list[Command]) -> bytes:
    """`ops.jsonl`: one canonical command per line, newline-terminated."""
    return b"".join(canon_json(c.model_dump()) + b"\n" for c in commands)


def manifest_bytes(m: Manifest) -> bytes:
    """Canonical manifest bytes without the signature: what the device signs."""
    return canon_json(m.model_dump(exclude={"signature"}))


def package_sha256(m: Manifest) -> str:
    """Hash of the signed manifest; the next package names it in prev_package_sha256 (B3)."""
    return hashlib.sha256(canon_json(m.model_dump())).hexdigest()


def export_package(
    commands: list[Command], key: Ed25519PrivateKey, header: dict[str, object]
) -> tuple[bytes, Manifest]:
    """Desktop side: fill seq range and ops hash into `header`, sign, zip. Returns (bytes, manifest)."""
    if not commands or any(c.local_seq is None for c in commands):
        raise _bad("commands must be non-empty and each needs local_seq")
    ops = ops_bytes(commands)
    try:
        m = Manifest.model_validate(
            header
            | {
                "local_seq_from": commands[0].local_seq,
                "local_seq_to": commands[-1].local_seq,
                "ops_count": len(commands),
                "ops_sha256": hashlib.sha256(ops).hexdigest(),
                "signature": None,
            }
        )
    except ValidationError as exc:
        raise _bad("manifest header does not match the schema") from exc
    _check_ops(m, commands)
    sig = Signature(alg="Ed25519", key_id=m.device_id, value=key.sign(manifest_bytes(m)).hex())
    m = m.model_copy(update={"signature": sig})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (("manifest.json", canon_json(m.model_dump())), ("ops.jsonl", ops)):
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))  # stable bytes
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue(), m


def _read_entry(z: zipfile.ZipFile, name: str, cap: int) -> bytes:
    info = z.getinfo(name)
    if info.file_size > cap:
        raise _bad(f"{name} is too large")
    with z.open(info) as f:
        data = f.read(cap + 1)
    if len(data) > cap:
        raise _bad(f"{name} is too large")
    return data


def _check_ops(m: Manifest, commands: tuple[Command, ...] | list[Command]) -> None:
    if m.local_seq_to < m.local_seq_from or m.ops_count != m.local_seq_to - m.local_seq_from + 1:
        raise _bad("local_seq range does not match ops_count: gap or duplicate in the outbox")
    if len(commands) != m.ops_count:
        raise _bad("ops_count does not match the commands")
    if m.command_schema_version not in COMMAND_SCHEMA_VERSIONS:
        raise _bad(f"command schema version {m.command_schema_version} is not supported")
    for i, c in enumerate(commands):
        if c.local_seq != m.local_seq_from + i:
            raise _bad(f"command {i} is out of seq order")
        if c.org_id != m.org_id or c.project_id != m.project_id or c.origin_device_id != m.device_id:
            raise _bad(f"command {i} is not for this org, project and device")
    if len({c.client_command_id for c in commands}) != len(commands):
        raise _bad("duplicate client_command_id")


def read_package(data: bytes, public_key: bytes) -> Package:
    """Cloud side: unzip with caps, verify the signature and ops hash, parse every command strictly."""
    if len(data) > MAX_PACKAGE_BYTES:
        raise _bad("package is too large")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sorted(z.namelist()) != sorted(_ENTRIES):
                raise _bad("package must hold exactly manifest.json and ops.jsonl")
            raw_m = _read_entry(z, "manifest.json", MAX_MANIFEST_BYTES)
            ops = _read_entry(z, "ops.jsonl", MAX_OPS_BYTES)
    except (zipfile.BadZipFile, KeyError, EOFError) as exc:  # zlib errors surface as BadZipFile
        raise _bad("not a zip package") from exc
    try:
        m = Manifest.model_validate_json(raw_m)
    except ValidationError as exc:
        raise _bad("manifest does not match the schema") from exc
    if m.signature is None or m.signature.key_id != m.device_id:
        raise _bad("manifest is not signed by its device")
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(
            bytes.fromhex(m.signature.value), manifest_bytes(m)
        )
    except (InvalidSignature, ValueError) as exc:
        raise _bad("signature does not verify") from exc
    if hashlib.sha256(ops).hexdigest() != m.ops_sha256:
        raise _bad("ops.jsonl does not match ops_sha256")
    lines = ops.split(b"\n")
    if lines[-1] != b"":
        raise _bad("ops.jsonl must end with a newline")
    try:
        commands = tuple(Command.model_validate_json(line) for line in lines[:-1])
    except ValidationError as exc:
        raise _bad("a command does not match the schema") from exc
    _check_ops(m, commands)
    return Package(manifest=m, commands=commands, sha256=package_sha256(m))
