"""Canonical encoding for hashes and keys (audit chain, idempotency request hash, sync packages).

JSON in the RFC 8785 (JCS) shape: object keys sorted, no whitespace, UTF-8. Values Shasmi needs beyond
JSON are written as strings with one fixed rule each, so the same value always hashes the same:
Decimal -> plain notation, no exponent, no trailing zeros, no "-0"; datetime -> UTC ISO 8601 with
microseconds and "Z"; UUID -> lower-case hyphenated; bytes -> lower-case hex. Floats are refused.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from shasmi.core.money import NumberError

__all__ = ["CanonError", "canon_decimal", "canon_json", "canon_value"]

_MAX_DIGITS = 60  # well above every domain (NUMERIC(24,10)); bounds checked before normalize()


class CanonError(ValueError):
    """A value has no canonical form (float, NaN, naive datetime, unknown type)."""


def canon_decimal(value: Decimal) -> str:
    """Plain-notation string of a finite Decimal: 1.50 -> '1.5', 1E+2 -> '100', -0 -> '0'."""
    if not value.is_finite():
        raise NumberError("not a finite number")
    if len(value.as_tuple().digits) > _MAX_DIGITS or abs(value.adjusted()) > _MAX_DIGITS:
        raise NumberError("number out of range")
    text = format(value.normalize(), "f")
    return "0" if text in ("-0", "0") else text


def _scalar(value: object) -> object:
    if isinstance(value, float):
        raise CanonError("floats have no canonical form here; use Decimal")
    if isinstance(value, Decimal):
        return canon_decimal(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise CanonError("naive datetime")
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(value, date | UUID):
        return value.isoformat() if isinstance(value, date) else str(value)
    if isinstance(value, bytes):
        return value.hex()
    raise CanonError(f"no canonical form for {type(value).__name__}")


def canon_value(value: object) -> object:
    """Turn a value into plain JSON types under the canonical rules."""
    if value is None or isinstance(value, bool | str | int):
        return value
    if isinstance(value, Mapping):
        if not all(isinstance(k, str) for k in value):
            raise CanonError("object keys must be strings")
        return {k: canon_value(v) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, bytes):
        return [canon_value(v) for v in value]
    return _scalar(value)


def canon_json(value: object) -> bytes:
    """Canonical UTF-8 JSON bytes of a value (sorted keys, no whitespace)."""
    return json.dumps(
        canon_value(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
