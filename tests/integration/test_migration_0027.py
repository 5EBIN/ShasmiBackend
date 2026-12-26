"""Migration 0027 on real Postgres: takeoff.read is seeded internal-only; existing internal roles get
takeoff.edit when they edit quantities and takeoff.read when they read projects; external roles get none."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from .conftest import World

SQL = Path(__file__).resolve().parents[2] / "migrations" / "sql" / "0027_takeoff_access.sql"


def _keys(world: World, role: str) -> set[str]:
    with world.admin.connect() as c:
        rows = c.execute(text("SELECT permission_key FROM shasmi.role_permissions WHERE role_id = :r"),
                         {"r": world.roles[role]})  # fmt: skip
        return {r[0] for r in rows}


def test_takeoff_read_seeded_internal_only(admin_engine: Engine) -> None:
    with admin_engine.connect() as c:
        row = c.execute(
            text("SELECT tier, external_ok FROM shasmi.permissions WHERE key = 'takeoff.read'")
        ).one()
    assert tuple(row) == ("LOW", False)


def test_backfill_gives_internal_roles_their_takeoff_keys(world: World) -> None:
    world.role("EST", "project.read", "boq.qty.edit")
    world.role("VIEW", "project.read")
    world.role("NONE", "cost.net.read")
    world.role("SUB", "quote.submit", audience="EXTERNAL")
    backfill = [
        s
        for s in re.split(r";\s*\n", SQL.read_text())
        if s.strip().startswith("INSERT INTO role_permissions")
    ]
    assert len(backfill) == 2
    for stmt in backfill:  # what the migration runs for roles that already exist, run again here
        world.sql(f"SET search_path = shasmi; {stmt}")
    assert {"takeoff.edit", "takeoff.read"} <= _keys(world, "EST")
    assert "takeoff.read" in _keys(world, "VIEW") and "takeoff.edit" not in _keys(world, "VIEW")
    assert not {"takeoff.edit", "takeoff.read"} & _keys(world, "NONE")
    assert not {"takeoff.edit", "takeoff.read"} & _keys(world, "SUB")
    for stmt in backfill:  # running it twice adds nothing
        world.sql(f"SET search_path = shasmi; {stmt}")
    assert len(_keys(world, "EST")) == 4


def test_external_role_cannot_hold_takeoff_read(world: World) -> None:
    world.role("SUB2", "quote.submit", audience="EXTERNAL")
    with pytest.raises(DBAPIError):
        world.sql(
            "INSERT INTO role_permissions (role_id, permission_key, org_id) VALUES (:r, 'takeoff.read', :o)",
            r=world.roles["SUB2"],
            o=world.org,
        )
