"""Run a write that may hit a unique index, without losing the command's transaction."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import TextClause
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

__all__ = ["UNIQUE_VIOLATION", "insert_unique"]

UNIQUE_VIOLATION = "23505"


def insert_unique(s: Session, stmt: TextClause, params: Mapping[str, Any]) -> bool:
    """Execute in a savepoint; False on a unique violation (RLS can hide the row it collides with)."""
    try:
        with s.begin_nested():
            s.execute(stmt, params)
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == UNIQUE_VIOLATION:
            return False
        raise
    return True
