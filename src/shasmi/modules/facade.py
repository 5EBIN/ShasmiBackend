"""What a module facade declares: its job and the permission keys its commands will use.

Sprint 1 builds projects, boq, library, ra and approvals in full; the other modules are facades only, so
their folders, names and keys exist for later sprints to fill in. A facade registers no commands. Since
Sprint 2 S0 a facade may own planned routes: their contract is final, each is marked `x-shasmi-stub` with
the track that builds it, and it answers 501 after its permission check until that track lands.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["Facade"]


@dataclass(frozen=True, slots=True)
class Facade:
    """A module not built yet: its job in a line and the catalogue keys it will check."""

    summary: str
    keys: tuple[str, ...] = ()
