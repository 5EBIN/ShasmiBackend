"""SQL for model suggestions (migration 0008). Runs in the caller's unit of work."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row
from shasmi.core.canon import canon_json

__all__ = ["decide", "get_for_update", "insert", "list_open"]

_INSERT = text("""
INSERT INTO shasmi.suggestions (id, org_id, project_id, kind, subject_id, proposal, explanation, model, score,
                                created_at)
VALUES (:id, :org, :project, :kind, :subject, CAST(:proposal AS jsonb), :explanation, :model, :score, :at)
""")
_GET = text("""
SELECT id, org_id, project_id, kind, subject_id, proposal, explanation, model, score, status, created_at,
       decided_by, command_id
  FROM shasmi.suggestions WHERE org_id = :org AND id = :id AND deleted_at IS NULL FOR UPDATE
""")
_OPEN = text("""
SELECT id, org_id, project_id, kind, subject_id, proposal, explanation, model, score, status, created_at,
       decided_by, command_id
  FROM shasmi.suggestions
 WHERE org_id = :org AND project_id = :project AND status = 'OPEN' AND deleted_at IS NULL
   AND (CAST(:subject AS uuid) IS NULL OR subject_id = :subject)
 ORDER BY score DESC NULLS LAST, created_at, id LIMIT 200
""")
_DECIDE = text("""
UPDATE shasmi.suggestions SET status = :status, decided_by = :by, decided_at = :at, command_id = :cmd,
       version = version + 1
 WHERE org_id = :org AND id = :id AND status = 'OPEN'
""")


def insert(s: Session, row: dict[str, Any]) -> None:
    """Store one new OPEN suggestion."""
    s.execute(_INSERT, row | {"proposal": canon_json(row["proposal"]).decode()})


def get_for_update(s: Session, org: UUID, sid: UUID) -> dict[str, Any] | None:
    """One live suggestion, locked until the deciding transaction ends."""
    return first_row(s, _GET, {"org": org, "id": sid})


def list_open(s: Session, org: UUID, project: UUID, subject: UUID | None) -> list[dict[str, Any]]:
    """Open suggestions of a project (optionally one item), best score first."""
    return all_rows(s, _OPEN, {"org": org, "project": project, "subject": subject})


def decide(s: Session, row: dict[str, Any]) -> bool:
    """Move an OPEN suggestion to ACCEPTED or DISMISSED; False if it was already decided."""
    return getattr(s.execute(_DECIDE, row), "rowcount", 0) == 1
