"""Hash-chained audit events (design rule 5; backend checklist H1).

hash = SHA-256(prev_hash || canon_json(fields)), fields = AUDIT_HASH_FIELDS (the ip is kept out, so it can
be nulled after 400 days without breaking the chain). `at` comes from the clock port, not DEFAULT now().
Appends take a per-(org, chain) advisory lock before reading the head; UNIQUE (org_id, chain_id,
prev_hash) refuses a fork if anything ever skips the lock.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from shasmi.adapters.db import audit_repo
from shasmi.core.canon import canon_json
from shasmi.platform.envelope import ActorKind
from shasmi.platform.ids import new_id

__all__ = [
    "AUDIT_HASH_FIELDS",
    "CLOUD_CHAIN",
    "HASH_ALG",
    "AuditEntry",
    "ChainBreak",
    "append",
    "event_hash",
    "verify",
]

CLOUD_CHAIN = UUID(int=0)
HASH_ALG = 1  # canon_json v1 + SHA-256
AUDIT_HASH_FIELDS = (
    "id", "org_id", "at", "actor_user_id", "actor_kind", "action", "subject_type", "subject_id", "detail",
    "chain_id", "hash_alg",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """What happened, before it is chained."""

    action: str  # permission key or system action
    actor_kind: ActorKind
    actor_user_id: UUID | None
    subject_type: str | None = None
    subject_id: UUID | None = None
    detail: Mapping[str, object] = field(default_factory=dict)
    ip: str | None = None


class ChainBreak(Exception):
    """The verifier found an event whose hash or link doesn't match."""


def event_hash(prev: bytes | None, fields: Mapping[str, Any]) -> bytes:
    """SHA-256 over the previous hash and the canonical encoding of the hashed fields."""
    body = canon_json({k: fields[k] for k in AUDIT_HASH_FIELDS})
    return hashlib.sha256((prev or b"") + body).digest()


def append(s: Session, org: UUID, entry: AuditEntry, at: datetime, chain: UUID = CLOUD_CHAIN) -> bytes:
    """Lock the chain, read its head, write the next event; returns its hash."""
    audit_repo.lock_audit_chain(s, org, chain)
    prev = audit_repo.audit_head(s, org, chain)
    fields: dict[str, Any] = {
        "id": new_id(),
        "org_id": org,
        "at": at,
        "actor_user_id": entry.actor_user_id,
        "actor_kind": entry.actor_kind.value,
        "action": entry.action,
        "subject_type": entry.subject_type,
        "subject_id": entry.subject_id,
        "detail": dict(entry.detail),
        "chain_id": chain,
        "hash_alg": HASH_ALG,
    }
    digest = event_hash(prev, fields)
    row = fields | {
        "detail": canon_json(fields["detail"]).decode(),
        "ip": entry.ip,
        "prev_hash": prev,
        "hash": digest,
    }
    audit_repo.audit_insert(s, row)
    return digest


def verify(rows: Iterable[Mapping[str, Any]]) -> int:
    """Walk one chain from its first event; raise ChainBreak on any mismatch. Returns the length."""
    by_prev: dict[bytes | None, Mapping[str, Any]] = {}
    for r in rows:
        prev = bytes(r["prev_hash"]) if r["prev_hash"] is not None else None
        if prev in by_prev:
            raise ChainBreak("fork: two events follow the same parent")
        by_prev[prev] = r
    prev_hash: bytes | None = None
    n = 0
    while prev_hash in by_prev:
        r = by_prev.pop(prev_hash)
        if r["hash_alg"] != HASH_ALG:
            raise ChainBreak(f"unknown hash_alg {r['hash_alg']}")
        expect = event_hash(prev_hash, r)
        if bytes(r["hash"]) != expect:
            raise ChainBreak(f"event {r['id']} was changed")
        prev_hash, n = expect, n + 1
    if by_prev:
        raise ChainBreak(f"{len(by_prev)} event(s) not linked to the chain")
    return n
