"""Problem types for RFC 9457 `application/problem+json` errors.

Every error the API returns has a stable `type` URI from this registry. Clients branch on `type`,
never on `title` or `detail`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

__all__ = ["PROBLEM_BASE", "Problem", "ProblemType", "ShasmiError"]

PROBLEM_BASE = "https://shasmi.app/errors/"


class ProblemType(StrEnum):
    """Stable error types; the value is the path under PROBLEM_BASE."""

    VALIDATION = "validation"
    AUTHN_REQUIRED = "authn/required"
    AUTHZ_DENIED = "authz/denied"
    AUTHZ_STEP_UP = "authz/step-up"
    NOT_FOUND = "not-found"
    CONFLICT_STALE_VERSION = "conflict/stale-version"
    CONFLICT_LOCKED = "conflict/locked"
    PRECONDITION_FAILED = "precondition/failed"  # If-Match names an older version (RFC 9110 13.1.1)
    PRECONDITION_REQUIRED = "precondition/required"  # If-Match missing (RFC 6585 3)
    IDEMPOTENCY_IN_PROGRESS = "idempotency/in-progress"
    IDEMPOTENCY_MISMATCH = "idempotency/key-reused"
    RATE_LIMITED = "rate-limited"
    NOT_IMPLEMENTED = "not-implemented"
    INTERNAL = "internal"

    @property
    def uri(self) -> str:
        """Absolute type URI."""
        return PROBLEM_BASE + self.value

    @property
    def status(self) -> int:
        """HTTP status for this type."""
        return _STATUS[self]


_STATUS: dict[ProblemType, int] = {
    ProblemType.VALIDATION: 422,
    ProblemType.AUTHN_REQUIRED: 401,
    ProblemType.AUTHZ_DENIED: 403,
    ProblemType.AUTHZ_STEP_UP: 403,
    ProblemType.NOT_FOUND: 404,
    ProblemType.CONFLICT_STALE_VERSION: 409,
    ProblemType.CONFLICT_LOCKED: 409,
    ProblemType.PRECONDITION_FAILED: 412,
    ProblemType.PRECONDITION_REQUIRED: 428,
    ProblemType.IDEMPOTENCY_IN_PROGRESS: 409,
    ProblemType.IDEMPOTENCY_MISMATCH: 422,
    ProblemType.RATE_LIMITED: 429,
    ProblemType.NOT_IMPLEMENTED: 501,
    ProblemType.INTERNAL: 500,
}


@dataclass(frozen=True, slots=True)
class Problem:
    """One RFC 9457 problem document."""

    type: ProblemType
    title: str
    detail: str | None = None
    instance: str | None = None  # the request id
    errors: list[dict[str, str]] = field(default_factory=list)  # field errors: {"field", "message"}

    def to_json(self) -> dict[str, object]:
        """Serialise for `application/problem+json`; internal details never appear here."""
        body: dict[str, object] = {"type": self.type.uri, "title": self.title, "status": self.type.status}
        if self.detail:
            body["detail"] = self.detail
        if self.instance:
            body["instance"] = self.instance
        if self.errors:
            body["errors"] = self.errors
        return body


class ShasmiError(Exception):
    """Raised by services; the API's one exception mapper turns it into a Problem."""

    def __init__(self, problem_type: ProblemType, title: str, detail: str | None = None) -> None:
        super().__init__(title)
        self.problem_type = problem_type
        self.title = title
        self.detail = detail

    def problem(self, instance: str | None = None) -> Problem:
        """Build the Problem for this error."""
        return Problem(self.problem_type, self.title, self.detail, instance)
