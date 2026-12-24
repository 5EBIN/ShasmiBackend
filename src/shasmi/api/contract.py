"""Shared OpenAPI pieces: the RFC 9457 problem schema every error response uses."""

from __future__ import annotations

from shasmi.platform.errors import PROBLEM_JSON

__all__ = ["ERROR_RESPONSES", "PROBLEM_SCHEMA"]

PROBLEM_SCHEMA = {
    "type": "object",
    "required": ["type", "title", "status"],
    "properties": {
        "type": {"type": "string", "format": "uri"},
        "title": {"type": "string"},
        "status": {"type": "integer"},
        "detail": {"type": "string"},
        "instance": {"type": "string"},
        "errors": {"type": "array", "items": {"type": "object", "additionalProperties": {"type": "string"}}},
    },
}
ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    "default": {"description": "Error (RFC 9457)", "content": {PROBLEM_JSON: {"schema": PROBLEM_SCHEMA}}}
}
