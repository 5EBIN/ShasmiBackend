"""Spreadsheet formula-injection guard for every export and for the grid's copy.

OWASP CSV Injection: a cell starting with = + - @ tab or carriage return (and their full-width forms)
can run as a formula. Such text cells get a leading apostrophe. Plain signed numbers are left alone.
"""

from __future__ import annotations

import re

__all__ = ["safe_cell"]

_TRIGGERS = ("=", "+", "-", "@", "\t", "\r", "\uff1d", "\uff0b", "\uff0d", "\uff20")
_SIGNED_NUMBER = re.compile(r"^[+-]?\d+(\.\d+)?$")


def safe_cell(text: str) -> str:
    """Return text that a spreadsheet will show as text, never evaluate."""
    stripped = text.lstrip(" ")
    if stripped.startswith(_TRIGGERS) and not _SIGNED_NUMBER.match(stripped):
        return "'" + text
    return text
