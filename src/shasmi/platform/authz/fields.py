"""Field-class redaction (RT-07): a field whose class the caller lacks is dropped, not blanked.

Classes come from the catalogue (`Perm.field_class`, e.g. NET_COST, MARGIN) and arrive on the
Decision as `field_classes`. Use the same function for JSON responses, exports and clipboard payloads.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

__all__ = ["redact", "redact_rows"]


def redact(row: Mapping[str, Any], classes: Mapping[str, str], allowed: frozenset[str]) -> dict[str, Any]:
    """Copy of `row` without the columns whose class (in `classes`) is not in `allowed`."""
    return {k: v for k, v in row.items() if (c := classes.get(k)) is None or c in allowed}


def redact_rows(
    rows: Iterable[Mapping[str, Any]], classes: Mapping[str, str], allowed: frozenset[str]
) -> list[dict[str, Any]]:
    """redact() for many rows."""
    return [redact(r, classes, allowed) for r in rows]
