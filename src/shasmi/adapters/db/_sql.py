"""Small helpers shared by the repositories."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import TextClause
from sqlalchemy.orm import Session

__all__ = ["all_rows", "first_row"]


def all_rows(s: Session, stmt: TextClause, params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every result row as a dict."""
    return [dict(r._mapping) for r in s.execute(stmt, params).all()]


def first_row(s: Session, stmt: TextClause, params: Mapping[str, Any]) -> dict[str, Any] | None:
    """The first result row as a dict, or None."""
    row = s.execute(stmt, params).first()
    return dict(row._mapping) if row else None
