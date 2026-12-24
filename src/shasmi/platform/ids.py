"""Time-ordered ids (UUIDv7, RFC 9562 section 5.7). Schema rule: every id is a UUIDv7.

Python 3.13 has no uuid.uuid7(); this is the RFC layout: 48-bit Unix milliseconds, version 7,
12 + 62 random bits. Ids sort by creation time but never decide order across devices (use rev).
"""

from __future__ import annotations

import os
import time
from uuid import UUID

__all__ = ["new_id"]


def new_id(unix_ms: int | None = None) -> UUID:
    """A new UUIDv7."""
    ms = time.time_ns() // 1_000_000 if unix_ms is None else unix_ms
    rand = int.from_bytes(os.urandom(10), "big")  # 80 bits; 74 used
    rand_a = rand >> 68 & 0xFFF
    rand_b = rand & ((1 << 62) - 1)
    value = (ms & ((1 << 48) - 1)) << 80 | 0x7 << 76 | rand_a << 64 | 0b10 << 62 | rand_b
    return UUID(int=value)
