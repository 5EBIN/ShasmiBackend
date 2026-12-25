"""SQL for spreadsheet imports (boq_imports), the resource names a print shows and job files."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from shasmi.adapters.db._sql import all_rows, first_row

__all__ = [
    "import_get",
    "import_insert",
    "import_lock",
    "import_set_applied",
    "import_set_parsed",
    "job_file",
    "resource_names",
]

_INSERT = text("""
INSERT INTO shasmi.boq_imports (id, org_id, project_id, file_name, size_bytes, sha256, source_key,
       requested_by, created_at, updated_at)
VALUES (:id, :org, :project, :file_name, :size_bytes, :sha256, :source_key, :by, :at, :at)
""")
_GET = text("""
SELECT id, project_id, file_name, size_bytes, sha256, source_key, parsed_key, status, sheets, mapping,
       issues, applied_bill_id, requested_by, version, created_at FROM shasmi.boq_imports
 WHERE id = :id AND org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_LOCK = text("""
SELECT id, project_id, file_name, size_bytes, sha256, source_key, parsed_key, status, sheets, mapping,
       issues, applied_bill_id, requested_by, version, created_at FROM shasmi.boq_imports
 WHERE id = :id AND org_id = :org AND project_id = :project AND deleted_at IS NULL FOR UPDATE
""")
_PARSED = text("""
UPDATE shasmi.boq_imports SET status = :status, parsed_key = :parsed_key, sheets = CAST(:sheets AS jsonb),
       mapping = CAST(:mapping AS jsonb), issues = CAST(:issues AS jsonb), updated_at = :at,
       version = version + 1
 WHERE id = :id AND org_id = :org
""")
_APPLIED = text("""
UPDATE shasmi.boq_imports SET status = 'APPLIED', applied_bill_id = :bill, issues = CAST(:issues AS jsonb),
       updated_at = :at, version = version + 1
 WHERE id = :id AND org_id = :org
""")
_RESOURCES = text("""
SELECT resource_code, description, unit FROM shasmi.project_resources
 WHERE org_id = :org AND project_id = :project AND deleted_at IS NULL
""")
_JOB = text("""
SELECT id, kind, status, requested_by, result_key FROM shasmi.jobs
 WHERE id = :id AND org_id = :org AND project_id = :project AND deleted_at IS NULL
""")


def import_insert(s: Session, row: Mapping[str, Any]) -> None:
    """Insert an import in PARSING."""
    s.execute(_INSERT, dict(row))


def import_get(s: Session, org: UUID, project: UUID, imp: UUID) -> dict[str, Any] | None:
    """A live import of the project."""
    return first_row(s, _GET, {"id": imp, "org": org, "project": project})


def import_lock(s: Session, org: UUID, project: UUID, imp: UUID) -> dict[str, Any] | None:
    """import_get() FOR UPDATE."""
    return first_row(s, _LOCK, {"id": imp, "org": org, "project": project})


def import_set_parsed(s: Session, org: UUID, imp: UUID, v: Mapping[str, Any], at: datetime) -> None:
    """Record a parse: READY with the parsed rows' key, or FAILED; sheets, mapping and issues as lists."""
    s.execute(
        _PARSED,
        {"id": imp, "org": org, "status": v["status"], "parsed_key": v.get("parsed_key"), "at": at,
         "sheets": json.dumps(v["sheets"]), "mapping": json.dumps(v["mapping"]),
         "issues": json.dumps(v["issues"])},
    )  # fmt: skip


def import_set_applied(s: Session, org: UUID, imp: UUID, v: Mapping[str, Any]) -> None:
    """Mark an import applied: v holds bill (the bill it went into), issues (list) and at."""
    s.execute(
        _APPLIED, {"id": imp, "org": org, "bill": v["bill"], "issues": json.dumps(v["issues"]), "at": v["at"]}
    )


def resource_names(s: Session, org: UUID, project: UUID) -> dict[str, tuple[str, str]]:
    """resource_code -> (description, unit) for the project's live resources."""
    return {
        r["resource_code"]: (r["description"], r["unit"])
        for r in all_rows(s, _RESOURCES, {"org": org, "project": project})
    }


def job_file(s: Session, org: UUID, project: UUID, job: UUID) -> dict[str, Any] | None:
    """A job of the project with its requester, status and result key."""
    return first_row(s, _JOB, {"id": job, "org": org, "project": project})
