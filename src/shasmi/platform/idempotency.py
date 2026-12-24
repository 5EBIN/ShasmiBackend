"""Idempotency-Key handling (IETF draft-ietf-httpapi-idempotency-key-header; design rule 4).

The key row is written in the command's own transaction, so it exists only if the command committed:
same key + same request replays the stored response; same key + different request is 422; a second
request while the first still runs is 409. Keys never cross users and expire after 24 hours.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from shasmi.adapters.db import command_repo
from shasmi.core.canon import canon_json, canon_value
from shasmi.core.problems import ProblemType, ShasmiError
from shasmi.platform.uow import UnitOfWork

__all__ = ["KEY_TTL", "Replay", "begin", "finish", "request_hash"]

KEY_TTL = timedelta(hours=24)
LEASE = timedelta(seconds=60)
MAX_KEY_LENGTH = 255


@dataclass(frozen=True, slots=True)
class Replay:
    """A stored response for a repeated request."""

    status_code: int
    headers: dict[str, str]
    body: Any


def request_hash(method: str, path: str, body: object) -> bytes:
    """SHA-256 of method, path and the canonical body."""
    return hashlib.sha256(method.upper().encode() + b" " + path.encode() + b"\n" + canon_json(body)).digest()


def begin(uow: UnitOfWork, key: str, req_hash: bytes) -> Replay | None:
    """Claim the key for this transaction, or return the stored response to replay."""
    if not key or len(key) > MAX_KEY_LENGTH or not key.isprintable():
        raise ShasmiError(ProblemType.VALIDATION, "Idempotency-Key must be 1-255 printable characters")
    s, c = uow.session, uow.caller
    if not command_repo.idem_lock(s, c.org_id, c.user_id, key):
        raise ShasmiError(
            ProblemType.IDEMPOTENCY_IN_PROGRESS, "A request with this Idempotency-Key is still running"
        )
    now = uow.now()
    row = command_repo.idem_get(s, c.org_id, c.user_id, key)
    if row is not None and (row["expires_at"] <= now or row["status"] != "DONE"):
        command_repo.idem_remove(s, c.org_id, c.user_id, key)  # expired, or left by a crashed run
        row = None
    if row is not None:
        if bytes(row["request_hash"]) != req_hash:
            raise ShasmiError(
                ProblemType.IDEMPOTENCY_MISMATCH, "This Idempotency-Key was used for another request"
            )
        return Replay(int(row["status_code"]), dict(row["response_headers"] or {}), row["response"])
    command_repo.idem_put(
        s, {"org": c.org_id, "user": c.user_id, "key": key, "hash": req_hash, "now": now,
            "locked_until": now + LEASE, "expires_at": now + KEY_TTL},
    )  # fmt: skip
    return None


def finish(
    uow: UnitOfWork, key: str, status_code: int, body: object, headers: dict[str, str] | None = None
) -> Any:
    """Store the response in the same transaction; returns the body as it will be replayed."""
    stored = canon_value(body)
    c = uow.caller
    row = {"org": c.org_id, "user": c.user_id, "key": key, "code": status_code}
    command_repo.idem_finish(uow.session, row, headers or {}, stored)
    return stored
