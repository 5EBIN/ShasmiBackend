"""Migration 0007 on real Postgres: the Sprint 1 keys are seeded and estimate.prepare/estimate.lock is an
SoD pair, so one role can't hold both."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from shasmi.platform.authz.catalogue import PERMISSIONS

from .conftest import World


def test_keys_seeded_with_catalogue_tiers(admin_engine: Engine) -> None:
    with admin_engine.connect() as c:
        rows = dict(c.execute(text("SELECT key, tier FROM shasmi.permissions")).all())
    for key in ("project.read", "boq.qty.edit", "markup.edit", "estimate.lock"):
        assert rows[key] == PERMISSIONS[key].tier


def test_prepare_and_lock_cannot_share_a_role(world: World) -> None:
    world.role("est", "estimate.prepare")
    with pytest.raises(DBAPIError):
        world.sql(
            "INSERT INTO role_permissions (role_id, permission_key, org_id) VALUES (:r, 'estimate.lock', :o)",
            r=world.roles["est"],
            o=world.org,
        )
