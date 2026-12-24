"""Authorization contract. T2 implements `require()`; T0 owns the permission catalogue and markers."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

__all__ = ["public_route"]

F = TypeVar("F", bound=Callable[..., object])


def public_route(reason: str) -> Callable[[F], F]:
    """Mark a route as open to anyone, with the reason. Every other route must use require()."""
    if not reason.strip():
        raise ValueError("a public route needs a reason")

    def mark(func: F) -> F:
        func.__shasmi_public__ = reason  # type: ignore[attr-defined]
        return func

    return mark
