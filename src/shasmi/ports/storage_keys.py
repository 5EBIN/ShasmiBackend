"""Object keys: every object lives under org/{org_id}/, and a caller's key can't climb out of it."""

from __future__ import annotations

from uuid import UUID

from shasmi.core.problems import ProblemType, ShasmiError

__all__ = ["MAX_KEY_BYTES", "org_key"]

MAX_KEY_BYTES = 900  # S3 allows 1024 bytes per key; leave room for the org/{uuid}/ prefix


def org_key(org_id: UUID, key: str) -> str:
    """The full key `org/{org_id}/{key}`; refuses empty, absolute, `..`, backslash and control characters."""
    parts = key.split("/")
    if (
        not key
        or key.startswith("/")
        or "\\" in key
        or any(p in ("", ".", "..") for p in parts)
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in key)
        or len(key.encode()) > MAX_KEY_BYTES
    ):
        raise ShasmiError(ProblemType.VALIDATION, "Bad storage key")
    return f"org/{org_id}/{key}"
