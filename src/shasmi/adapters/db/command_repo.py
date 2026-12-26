"""Idempotency keys, outbox and jobs. All rows are written in the command's transaction."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row

__all__ = [
    "idem_finish",
    "idem_get",
    "idem_lock",
    "idem_put",
    "idem_remove",
    "job_claim",
    "job_finish",
    "job_heartbeat",
    "job_insert",
    "job_owners",
    "outbox_insert",
    "outbox_mark_published",
    "outbox_pending",
]

_IDEM_LOCK = text(
    "SELECT pg_try_advisory_xact_lock("
    "hashtextextended('shasmi.idem:' || :org || ':' || :user || ':' || :key, 0))"
)
_IDEM_GET = text("""
SELECT request_hash, status, locked_until, status_code, response_headers, response, expires_at
  FROM shasmi.idempotency_keys WHERE org_id = :org AND user_id = :user AND key = :key
""")
_IDEM_DEL = text("DELETE FROM shasmi.idempotency_keys WHERE org_id = :org AND user_id = :user AND key = :key")
_IDEM_PUT = text("""
INSERT INTO shasmi.idempotency_keys
       (org_id, user_id, key, request_hash, status, locked_until, created_at, expires_at)
VALUES (:org, :user, :key, :hash, 'IN_PROGRESS', :locked_until, :now, :expires_at)
""")
_IDEM_DONE = text("""
UPDATE shasmi.idempotency_keys SET status = 'DONE', status_code = :code,
       response_headers = CAST(:headers AS jsonb), response = CAST(:body AS jsonb)
 WHERE org_id = :org AND user_id = :user AND key = :key
""")
_OUTBOX = text("""
INSERT INTO shasmi.outbox (id, org_id, topic, payload, created_at)
VALUES (:id, :org, :topic, CAST(:payload AS jsonb), :at)
""")
_OUTBOX_PENDING = text("""
SELECT id, org_id, topic, payload FROM shasmi.outbox WHERE org_id = :org AND published_at IS NULL
 ORDER BY created_at, id LIMIT :limit FOR UPDATE SKIP LOCKED
""")
_OUTBOX_TAKE = text("""
SELECT id, org_id, topic, payload, created_at
  FROM shasmi_priv.outbox_take(CAST(:topics AS text[]), :limit, :at) ORDER BY created_at, id
""")
_OUTBOX_DONE = text("UPDATE shasmi.outbox SET published_at = :at WHERE id = ANY(:ids) AND org_id = :org")
_JOB = text("""
INSERT INTO shasmi.jobs
       (id, org_id, project_id, kind, payload, requested_by, run_after, max_attempts, created_at)
VALUES (:id, :org, :project, :kind, CAST(:payload AS jsonb), :by, :run_after, :max_attempts, :at)
""")
_JOB_CLAIM = text("""
UPDATE shasmi.jobs SET status = 'RUNNING', locked_until = :lease, attempts = attempts + 1
 WHERE id = (SELECT id FROM shasmi.jobs
              WHERE org_id = :org AND requested_by = :user AND deleted_at IS NULL AND attempts < max_attempts
                AND ((status = 'QUEUED' AND run_after <= :now)
                     OR (status = 'RUNNING' AND locked_until < :now))
              ORDER BY run_after, id LIMIT 1 FOR UPDATE SKIP LOCKED)
RETURNING id, project_id, kind, payload, requested_by, attempts
""")
_JOB_OWNERS = text("SELECT org_id, requested_by FROM shasmi_priv.claimable_job_owners(:now, :limit)")
_JOB_BEAT = text(
    "UPDATE shasmi.jobs SET locked_until = :lease WHERE id = :id AND org_id = :org AND status = 'RUNNING'"
)
_JOB_END = text("""
UPDATE shasmi.jobs SET status = :status, last_error = :error, result_key = :result_key, locked_until = NULL,
       finished_at = CASE WHEN :status = 'QUEUED' THEN NULL ELSE CAST(:at AS timestamptz) END,
       run_after = CASE WHEN :status = 'QUEUED' THEN CAST(:run_after AS timestamptz) ELSE run_after END
 WHERE id = :id AND org_id = :org
""")


def idem_lock(s: Session, org: UUID, user: UUID, key: str) -> bool:
    """Try to own the key for this transaction; False means another request is running with it."""
    return bool(s.execute(_IDEM_LOCK, {"org": str(org), "user": str(user), "key": key}).scalar())


def idem_get(s: Session, org: UUID, user: UUID, key: str) -> dict[str, Any] | None:
    """The stored key row, or None."""
    return first_row(s, _IDEM_GET, {"org": org, "user": user, "key": key})


def idem_remove(s: Session, org: UUID, user: UUID, key: str) -> None:
    """Drop an expired or abandoned key."""
    s.execute(_IDEM_DEL, {"org": org, "user": user, "key": key})


def idem_put(s: Session, row: dict[str, Any]) -> None:
    """Insert the key as IN_PROGRESS (row: org, user, key, hash, now, locked_until, expires_at)."""
    s.execute(_IDEM_PUT, row)


def idem_finish(s: Session, row: dict[str, Any], headers: dict[str, str], body: object) -> None:
    """Store the response for replay (row: org, user, key, code)."""
    s.execute(_IDEM_DONE, row | {"headers": json.dumps(headers), "body": json.dumps(body)})


def outbox_insert(s: Session, row: dict[str, Any]) -> None:
    """One outbox row (payload already canonical JSON text)."""
    s.execute(_OUTBOX, row)


def outbox_pending(s: Session, org: UUID, limit: int) -> list[dict[str, Any]]:
    """Unpublished rows, oldest first, locked so two relays never publish the same row."""
    return all_rows(s, _OUTBOX_PENDING, {"org": org, "limit": limit})


def outbox_take(s: Session, topics: list[str], limit: int, at: datetime) -> list[dict[str, Any]]:
    """Mark the oldest unpublished events of `topics` published and return them, oldest first; only
    shasmi_worker may call it (migration 0021). The mark rolls back with the caller's transaction."""
    return all_rows(s, _OUTBOX_TAKE, {"topics": topics, "limit": limit, "at": at})


def outbox_mark_published(s: Session, org: UUID, ids: list[UUID], at: datetime) -> None:
    """Mark rows published."""
    s.execute(_OUTBOX_DONE, {"org": org, "ids": ids, "at": at})


def job_insert(s: Session, row: dict[str, Any]) -> None:
    """Queue one job."""
    s.execute(_JOB, row)


def job_claim(s: Session, org: UUID, user: UUID, now: datetime, lease: datetime) -> dict[str, Any] | None:
    """Claim the user's next ready job (or one whose lease ran out) with SKIP LOCKED."""
    return first_row(s, _JOB_CLAIM, {"org": org, "user": user, "now": now, "lease": lease})


def job_owners(s: Session, now: datetime, limit: int) -> list[tuple[UUID, UUID]]:
    """(org, requester) pairs with claimable jobs; only shasmi_worker may call it (migration 0004)."""
    return [(r.org_id, r.requested_by) for r in s.execute(_JOB_OWNERS, {"now": now, "limit": limit}).all()]


def job_heartbeat(s: Session, org: UUID, job: UUID, lease: datetime) -> None:
    """Extend a running job's lease."""
    s.execute(_JOB_BEAT, {"org": org, "id": job, "lease": lease})


def job_finish(s: Session, row: dict[str, Any]) -> None:
    """End a job: DONE, FAILED, or QUEUED to retry (row: org, id, status, at, error, result_key)."""
    s.execute(_JOB_END, {"error": None, "result_key": None, "run_after": None} | row)
