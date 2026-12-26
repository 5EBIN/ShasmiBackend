"""The Python permission catalogue and the database seed (every migration's SQL, in order) agree."""

import re
from pathlib import Path

from shasmi.platform.authz.catalogue import PERMISSIONS

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
ROW = re.compile(r"\('([a-z_.]+)','([a-z_]+)','[^']*','(LOW|HIGH|CRITICAL)',(true|false),(NULL|'[A-Z_]+')\)")
UPDATE = re.compile(r"SET tier = '(LOW|HIGH|CRITICAL)' WHERE key = '([a-z_.]+)'")


def _seed() -> dict[str, tuple[str, str, bool, str | None]]:
    rows: dict[str, tuple[str, str, bool, str | None]] = {}
    for path in sorted((MIGRATIONS / "sql").glob("0*.sql")):
        for k, m, t, e, f in ROW.findall(path.read_text(encoding="utf-8")):
            assert k not in rows, f"{k} seeded twice"
            rows[k] = (m, t, e == "true", None if f == "NULL" else f.strip("'"))
    for path in sorted((MIGRATIONS / "versions").glob("0*.py")):
        for tier, key in UPDATE.findall(path.read_text(encoding="utf-8")):
            module, _, external, field = rows[key]
            rows[key] = (module, tier, external, field)
    return rows


def test_catalogue_matches_seed() -> None:
    seed = _seed()
    assert len(seed) == 48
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
