"""ops/db/roles-bootstrap.sql must recreate every cluster-level statement in the migrations.

pg_dump carries no roles, memberships or role settings; a restore that misses one runs with no tenant
policies or no timeouts (ops audit probe p3). This test fails when a migration adds a role, membership,
role setting or extension the bootstrap lacks.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GLOBAL = re.compile(
    r"(CREATE ROLE \w+[^;]*?;|GRANT shasmi_\w+ TO [^;]+;|ALTER ROLE \w+ SET [^;]+;|"
    r"CREATE EXTENSION IF NOT EXISTS \w+\s+SCHEMA \w+;|REVOKE CREATE ON SCHEMA public FROM PUBLIC;)"
)


def _norm(s: str) -> set[str]:
    s = re.sub(r"--[^\n]*", "", s)
    return {re.sub(r"\s+", " ", m) for m in GLOBAL.findall(s)}


def test_bootstrap_covers_every_cluster_statement_in_migrations() -> None:
    files = [*(ROOT / "migrations" / "sql").glob("*.sql"), *(ROOT / "migrations" / "versions").glob("*.py")]
    found: set[str] = set()
    for f in files:
        found |= _norm(f.read_text(encoding="utf-8"))
    boot = _norm((ROOT / "ops" / "db" / "roles-bootstrap.sql").read_text(encoding="utf-8"))
    assert len(found) >= 16, "role statements not found in migrations"
    assert found - boot == set()
