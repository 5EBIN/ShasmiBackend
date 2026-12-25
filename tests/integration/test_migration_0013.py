"""Migration 0013: one permissive policy per command on orgs and org_memberships, with the same access."""

from __future__ import annotations

import uuid

from sqlalchemy import Engine, text

from .conftest import World, as_app

PERMISSIVE_PER_CMD = """
SELECT p.tablename, c.cmd, count(*) FROM pg_policies p
CROSS JOIN (VALUES ('SELECT'),('INSERT'),('UPDATE'),('DELETE')) c(cmd)
WHERE p.schemaname = 'shasmi' AND p.tablename IN ('orgs','org_memberships') AND p.permissive = 'PERMISSIVE'
  AND p.cmd IN (c.cmd, 'ALL')
GROUP BY 1, 2 HAVING count(*) > 1
"""


def test_one_permissive_policy_per_command(admin_engine: Engine) -> None:
    with admin_engine.connect() as c:
        assert c.execute(text(PERMISSIVE_PER_CMD)).all() == []


def test_member_lookup_still_works_and_rows_stay_isolated(world: World, app_engine: Engine) -> None:
    u = world.user("est")
    world.sql("UPDATE orgs SET slug = :s WHERE id = :o", s=f"co-{world.org.hex[:8]}", o=world.org)
    other = uuid.uuid4()
    with world.admin.begin() as c:
        c.execute(
            text("INSERT INTO shasmi.orgs (id, name, currency) VALUES (:o, 'other', 'AED')"), {"o": other}
        )
    with app_engine.begin() as c:  # before an org is bound: only the definer lookup can see across orgs
        c.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": str(u)})
        found = c.execute(
            text("SELECT shasmi_priv.member_org(:s)"), {"s": f"co-{world.org.hex[:8]}"}
        ).scalar()
        assert found == world.org
        assert c.execute(text("SELECT count(*) FROM shasmi.orgs")).scalar_one() == 0
        assert c.execute(text("SELECT count(*) FROM shasmi.org_memberships")).scalar_one() == 0
    with app_engine.begin() as c:
        as_app(c, world.org, u)
        assert {r[0] for r in c.execute(text("SELECT id FROM shasmi.orgs"))} == {world.org}
        assert (
            c.execute(
                text("SELECT count(*) FROM shasmi.org_memberships WHERE org_id = :o"), {"o": other}
            ).scalar_one()
            == 0
        )
