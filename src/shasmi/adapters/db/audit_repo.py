"""Audit chain storage: one chain per (org, chain_id), appends serialised by an advisory lock."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows

__all__ = ["audit_head", "audit_insert", "audit_rows", "lock_audit_chain"]

_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('shasmi.audit:' || :org || ':' || :chain, 0))")
_HEAD = text("""
SELECT a.hash FROM shasmi.audit_events a
 WHERE a.org_id = :org AND a.chain_id = :chain
   AND NOT EXISTS (SELECT 1 FROM shasmi.audit_events b
                    WHERE b.org_id = a.org_id AND b.chain_id = a.chain_id AND b.prev_hash = a.hash)
""")
_INSERT = text("""
INSERT INTO shasmi.audit_events (id, org_id, at, actor_user_id, actor_kind, action, subject_type, subject_id,
                                 detail, ip, chain_id, hash_alg, prev_hash, hash)
VALUES (:id, :org_id, :at, :actor_user_id, :actor_kind, :action, :subject_type, :subject_id,
        CAST(:detail AS jsonb), CAST(:ip AS inet), :chain_id, :hash_alg, :prev_hash, :hash)
""")
_ROWS = text("""
SELECT id, org_id, at, actor_user_id, actor_kind, action, subject_type, subject_id, detail, chain_id,
       hash_alg, prev_hash, hash FROM shasmi.audit_events WHERE org_id = :org AND chain_id = :chain
""")


def lock_audit_chain(s: Session, org: UUID, chain: UUID) -> None:
    """Serialise appends to one chain until the transaction ends (fork guard is the backstop)."""
    s.execute(_LOCK, {"org": str(org), "chain": str(chain)})


def audit_head(s: Session, org: UUID, chain: UUID) -> bytes | None:
    """Hash of the chain's last event (the one nobody points to), or None for an empty chain."""
    rows = s.execute(_HEAD, {"org": org, "chain": chain}).scalars().all()
    if len(rows) > 1:
        raise RuntimeError(
            "audit chain has more than one head"
        )  # the UNIQUE fork guard makes this impossible
    return bytes(rows[0]) if rows else None


def audit_insert(s: Session, row: dict[str, Any]) -> None:
    """Insert one prepared event row (hash already computed)."""
    s.execute(_INSERT, row)


def audit_rows(s: Session, org: UUID, chain: UUID) -> list[dict[str, Any]]:
    """Every event of one chain, unordered (the verifier orders by prev_hash links)."""
    return all_rows(s, _ROWS, {"org": org, "chain": chain})
