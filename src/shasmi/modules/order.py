"""Fractional sort keys: a key strictly between two others, so inserting never renumbers siblings.

Keys are base-36 digit strings compared in byte order ("C" collation) with no trailing "0"; the
midpoint algorithm is the one in rocicorp/fractional-indexing (CC0), written fresh here. Removed
siblings keep their keys, so callers pass neighbours from live and removed rows alike.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from shasmi.core.problems import ProblemType, ShasmiError

__all__ = ["DIGITS", "key_after", "key_between", "key_for"]

DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _midpoint(a: str, b: str | None) -> str:
    """A key strictly between `a` and `b` (`b` None = no upper bound); `a` may be empty."""
    if b is not None:
        n = 0
        while n < len(b) and (a[n] if n < len(a) else "0") == b[n]:
            n += 1
        if n > 0:
            return b[:n] + _midpoint(a[n:], b[n:])
    da = DIGITS.index(a[0]) if a else 0
    db = DIGITS.index(b[0]) if b else len(DIGITS)
    if db - da > 1:
        return DIGITS[(da + db) // 2]
    if b is not None and len(b) > 1:
        return b[:1]
    return DIGITS[da] + _midpoint(a[1:], None)


def key_between(a: str | None, b: str | None) -> str:
    """A key after `a` and before `b`; None means open at that end. Raises if a >= b."""
    if a is not None and b is not None and a >= b:
        raise ValueError("a must sort before b")
    for k in (a, b):
        if k is not None and (not k or k.endswith("0") or any(c not in DIGITS for c in k)):
            raise ValueError("not a sort key")
    return _midpoint(a or "", b)


def key_after(keys: Sequence[str], after: str | None) -> str:
    """A key right after `after` (None = before every key) among sorted `keys`."""
    nxt = next((k for k in keys if after is None or k > after), None)
    return key_between(after, nxt)


def key_for(rows: Sequence[Mapping[str, Any]], after: UUID | None, first: bool) -> str:
    """A key among sibling rows ({id, sort_key, live}, sorted): after the live `after`, first, or last."""
    keys = [str(r["sort_key"]) for r in rows]
    if first:
        return key_after(keys, None)
    if after is None:
        return key_after(keys, keys[-1] if keys else None)
    hit = next((r for r in rows if r["id"] == after and r["live"]), None)
    if hit is None:
        raise ShasmiError(ProblemType.VALIDATION, "after_id is not a sibling here")
    return key_after(keys, str(hit["sort_key"]))
