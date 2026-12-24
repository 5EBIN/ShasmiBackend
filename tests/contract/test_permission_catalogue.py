"""The Python permission catalogue and the database seed (0001 plus later migrations) agree."""

import re
from pathlib import Path

from shasmi.platform.authz.catalogue import PERMISSIONS

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
ROW = re.compile(r"\('([a-z_.]+)','([a-z_]+)','[^']*','(LOW|HIGH|CRITICAL)',(true|false),(NULL|'[A-Z_]+')\)")
UPDATE = re.compile(r"SET tier = '(LOW|HIGH|CRITICAL)' WHERE key = '([a-z_.]+)'")


def _seed() -> dict[str, tuple[str, str, bool, str | None]]:
    sql = (MIGRATIONS / "sql" / "0001_schema_v0_6.sql").read_text(encoding="utf-8")
    rows = {
        k: (m, t, e == "true", None if f == "NULL" else f.strip("'")) for k, m, t, e, f in ROW.findall(sql)
    }
    for path in sorted((MIGRATIONS / "versions").glob("0*.py")):
        for tier, key in UPDATE.findall(path.read_text(encoding="utf-8")):
            module, _, external, field = rows[key]
            rows[key] = (module, tier, external, field)
    return rows


def test_catalogue_matches_seed() -> None:
    seed = _seed()
    assert len(seed) == 11
    assert set(seed) == set(PERMISSIONS)
    for key, (module, tier, external, field) in seed.items():
        perm = PERMISSIONS[key]
        assert (perm.module, perm.tier, perm.external_ok, perm.field_class) == (
            module,
            tier,
            external,
            field,
        ), key


def test_catalogue_rules() -> None:
    for key, perm in PERMISSIONS.items():
        if re.search(r"\.(approve|certify|lock|award|open)$", key):
            assert perm.tier == "CRITICAL", key
        if perm.tier == "CRITICAL":
            assert not perm.external_ok, key
