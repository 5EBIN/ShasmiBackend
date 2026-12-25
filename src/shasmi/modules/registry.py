"""The command bus with every module's commands registered (routes and sync replay use this one)."""

from __future__ import annotations

from shasmi.modules.boq import commands as boq_commands
from shasmi.modules.boq import markups
from shasmi.modules.projects import commands as project_commands
from shasmi.platform.bus import CommandBus

__all__ = ["BUS", "build_bus"]


def build_bus() -> CommandBus:
    """A bus with all module commands."""
    bus = CommandBus()
    project_commands.register(bus)
    boq_commands.register(bus)
    markups.register(bus)
    return bus


BUS = build_bus()
