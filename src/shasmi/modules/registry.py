"""The command bus with every module's commands registered (routes and sync replay use this one)."""

from __future__ import annotations

from shasmi.modules.admin import commands as admin_commands
from shasmi.modules.admin import mfa as admin_mfa
from shasmi.modules.approvals import commands as approval_commands
from shasmi.modules.boq import commands as boq_commands
from shasmi.modules.boq import crews, layout, markups, price_codes, recalc
from shasmi.modules.library import commands as library_commands
from shasmi.modules.library import versions as library_versions
from shasmi.modules.notifications import settings as notification_settings
from shasmi.modules.post_contract import commands as post_contract_commands
from shasmi.modules.procurement import commands as procurement_commands
from shasmi.modules.projects import commands as project_commands
from shasmi.modules.ra import commands as ra_commands
from shasmi.modules.reports import commands as report_commands
from shasmi.modules.revisions import commands as revision_commands
from shasmi.modules.schedule import commands as schedule_commands
from shasmi.modules.takeoff import commands as takeoff_commands
from shasmi.platform.bus import CommandBus

__all__ = ["BUS", "build_bus"]


def build_bus() -> CommandBus:
    """A bus with all module commands."""
    bus = CommandBus()
    project_commands.register(bus)
    boq_commands.register(bus)
    markups.register(bus)
    recalc.register(bus)
    price_codes.register(bus)
    crews.register(bus)
    layout.register(bus)
    revision_commands.register(bus)
    library_commands.register(bus)
    library_versions.register(bus)
    ra_commands.register(bus)
    report_commands.register(bus)
    takeoff_commands.register(bus)
    approval_commands.register(bus)
    procurement_commands.register(bus)
    notification_settings.register(bus)
    post_contract_commands.register(bus)
    schedule_commands.register(bus)
    admin_commands.register(bus)
    admin_commands.register(bus, admin_mfa.COMMANDS)
    return bus


BUS = build_bus()
