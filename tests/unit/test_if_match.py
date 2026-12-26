"""If-Match parsing: a missing tag is 428, a weak, unreadable or zero tag is 412 (never a 500)."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from shasmi.api.routes._http import if_match
from shasmi.core.problems import ProblemType, ShasmiError


def _req(tag: str | None) -> Request:
    headers = [] if tag is None else [(b"if-match", tag.encode())]
    return Request({"type": "http", "method": "PATCH", "path": "/", "headers": headers})


def test_strong_tag_is_its_version() -> None:
    assert if_match(_req('"3"')) == 3


@pytest.mark.parametrize(
    ("tag", "problem"),
    [
        (None, ProblemType.PRECONDITION_REQUIRED),
        ('W/"3"', ProblemType.PRECONDITION_FAILED),
        ('"x"', ProblemType.PRECONDITION_FAILED),
        ('"0"', ProblemType.PRECONDITION_FAILED),
        ('"000"', ProblemType.PRECONDITION_FAILED),
    ],
)
def test_bad_tags_are_refused(tag: str | None, problem: ProblemType) -> None:
    with pytest.raises(ShasmiError) as err:
        if_match(_req(tag))
    assert err.value.problem_type is problem
