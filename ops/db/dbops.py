#!/usr/bin/env python3
"""Shasmi database backup, restore and restore drill.

    dbops.py backup  --out DIR [--s3 s3://bucket/prefix]
    dbops.py restore --dump FILE [--login-role NAME:ENV ...]
    dbops.py drill   --dump FILE [--pg-bin DIR] [--log docs/runbooks/drill-log.md]

Connection strings come from the environment, never argv (argv shows in `ps`):
SHASMI_BACKUP_DSN (source, a role that bypasses RLS, e.g. Supabase `postgres`) and SHASMI_RESTORE_DSN
(target superuser). Passwords go in PGPASSWORD or a pgpass file; a DSN that carries one is refused.

backup: one REPEATABLE READ snapshot is exported and handed to `pg_dump --snapshot`, so the per-table
row counts in the manifest describe exactly the rows in the dump (PostgreSQL docs, pg_dump --snapshot).
restore: refuses a target that already has the shasmi schema (restores always go to a new database or
cluster, never in place), checks the dump's SHA-256, runs ops/db/roles-bootstrap.sql first, restores,
then checks row counts against the manifest and runs the DB gates.
drill: does a restore into a throwaway local cluster, times it and appends a row to the drill log.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = ROOT / "ops" / "db" / "roles-bootstrap.sql"
GATES = ROOT / "tools" / "gates"
SCHEMAS = ("shasmi", "shasmi_priv", "shasmi_migrations")
_PASSWORD = re.compile(r"(password\s*=|://[^/@:]+:[^/@]+@)", re.I)


class OpsError(RuntimeError):
    """A step failed; the message says which and why."""


@dataclass(frozen=True)
class Manifest:
    """What a backup holds, written next to the dump as <dump>.json."""

    dump: str
    sha256: str
    size: int
    created_at: str
    alembic_head: str
    server_version: str
    counts: dict[str, int]

    def to_json(self) -> str:
        """Stable JSON."""
        return json.dumps(self.__dict__, indent=2, sort_keys=True) + "\n"

    @staticmethod
    def load(path: Path) -> Manifest:
        """Read a manifest file."""
        raw = json.loads(path.read_text(encoding="utf-8"))
        return Manifest(**{k: raw[k] for k in Manifest.__dataclass_fields__})


def dsn_from_env(name: str) -> str:
    """The DSN in env var `name`; refused if missing or if it embeds a password."""
    dsn = os.environ.get(name, "").strip()
    if not dsn:
        raise OpsError(f"{name} is not set")
    if _PASSWORD.search(dsn):
        raise OpsError(f"{name} embeds a password: put it in PGPASSWORD or a pgpass file")
    return dsn


def sha256_of(path: Path) -> str:
    """Hex SHA-256 of a file."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def count_diff(want: dict[str, int], got: dict[str, int]) -> list[str]:
    """Tables whose row count differs between the manifest and the restored copy."""
    return [
        f"{t}: backup {want.get(t)} restored {got.get(t)}"
        for t in sorted(set(want) | set(got))
        if want.get(t) != got.get(t)
    ]


def gate_violations(psql_output: str) -> list[str]:
    """Rows printed by db-gate.sql under a G-header; every row is a violation."""
    bad, head = [], ""
    for line in psql_output.splitlines():
        if re.match(r"^G\d\d ", line):
            head = line.split()[0]
        elif line.strip():
            bad.append(f"{head} {line.strip()}")
    return bad


def drill_log_row(m: Manifest, source: str, restore_s: float, total_s: float, gates: str) -> str:
    """One Markdown table row for docs/runbooks/drill-log.md."""
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    rows = sum(m.counts.values())
    return (
        f"| {day} | {m.dump} (sha256 {m.sha256[:12]}) | {source} | {m.alembic_head} | {rows} "
        f"| {restore_s:.1f} s | {total_s:.1f} s | {gates} |"
    )


def _run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
    r = subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)  # type: ignore[call-overload]  # noqa: S603
    if r.returncode:
        raise OpsError(f"{Path(cmd[0]).name} failed ({r.returncode}): {r.stderr.strip()[-600:]}")
    return r  # type: ignore[no-any-return]


def _psql(dsn: str, *args: str) -> str:
    return _run(["psql", dsn, "-AtX", "-v", "ON_ERROR_STOP=1", *args]).stdout


def _counts(cur: psycopg.Connection[tuple[object, ...]]) -> dict[str, int]:
    names = cur.execute(
        "SELECT schemaname, tablename FROM pg_tables WHERE schemaname = ANY(%s) ORDER BY 1, 2",
        (list(SCHEMAS),),
    ).fetchall()
    out: dict[str, int] = {}
    for s, t in names:
        q = sql.SQL("SELECT count(*) FROM {}.{}").format(sql.Identifier(str(s)), sql.Identifier(str(t)))
        row = cur.execute(q).fetchone()
        out[f"{s}.{t}"] = int(str(row[0])) if row else 0
    return out


def table_counts(dsn: str) -> dict[str, int]:
    """Exact row count of every table in Shasmi's schemas."""

    with psycopg.connect(dsn) as c:
        return _counts(c)


def backup(out_dir: Path, s3: str | None) -> Manifest:
    """Snapshot-consistent pg_dump -Fc plus manifest; optional upload to an Object Lock bucket."""

    dsn = dsn_from_env("SHASMI_BACKUP_DSN")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dump = out_dir / f"shasmi-{stamp}.dump"
    with psycopg.connect(dsn, autocommit=False) as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        snap = c.execute("SELECT pg_export_snapshot()").fetchone()
        head = c.execute("SELECT version_num FROM shasmi_migrations.alembic_version").fetchone()
        ver = c.execute("SHOW server_version").fetchone()
        counts = _counts(c)
        assert snap and head and ver
        args = ["pg_dump", "-Fc", "--snapshot", str(snap[0]), "-f", str(dump), "-d", dsn]
        for s in SCHEMAS:
            args += ["-n", s]
        _run(args)
        c.rollback()
    m = Manifest(dump.name, sha256_of(dump), dump.stat().st_size, stamp, str(head[0]), str(ver[0]), counts)
    man = dump.with_suffix(".dump.json")
    man.write_text(m.to_json(), encoding="utf-8")
    if s3:
        for f in (dump, man):
            _run(["aws", "s3", "cp", str(f), f"{s3.rstrip('/')}/{f.name}", "--checksum-algorithm", "SHA256"])
    return m


def restore(dump: Path, target: str, login_roles: list[tuple[str, str]]) -> tuple[Manifest, list[str]]:
    """Restore into an empty database; returns the manifest and every problem found afterwards."""
    m = Manifest.load(dump.with_suffix(".dump.json"))
    if sha256_of(dump) != m.sha256:
        raise OpsError("dump SHA-256 differs from its manifest: corrupt or replaced file")
    if _psql(target, "-c", "SELECT 1 FROM pg_namespace WHERE nspname='shasmi'").strip():
        raise OpsError("target already has the shasmi schema: restore into a new database, never in place")
    _psql(target, "-f", str(BOOTSTRAP))
    for name, env in login_roles:
        _create_login(target, name, env)
    _run(["pg_restore", "--exit-on-error", "--single-transaction", "-d", target, str(dump)])
    problems = count_diff(m.counts, table_counts(target))
    problems += run_gates(target, m.alembic_head)
    return m, problems


def _create_login(dsn: str, name: str, env: str) -> None:

    pw = os.environ.get(env)
    if not pw:
        raise OpsError(f"{env} is not set (password for login role {name}, from Secrets Manager)")
    q = sql.SQL(
        "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {lit}) THEN "
        "CREATE ROLE {id} LOGIN NOBYPASSRLS IN ROLE shasmi_app; END IF; END $$; "
        "ALTER ROLE {id} PASSWORD {pw}"
    ).format(lit=sql.Literal(name), id=sql.Identifier(name), pw=sql.Literal(pw))
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(q)


def run_gates(dsn: str, head: str) -> list[str]:
    """DB gate (G01-G22) and ops gate R1-R8 against the restored copy."""
    if not (GATES / "db-gate.sql").exists():
        return ["tools/gates missing: cannot verify the restore"]
    out = _psql(dsn, "-v", "app_schema=shasmi", "-v", "app_role=shasmi_app", "-f", str(GATES / "db-gate.sql"))
    bad = gate_violations(out)
    r = subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(GATES / "ops_gate.py"), "db", dsn, "--head", head],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode:
        bad += [ln for ln in (r.stdout + r.stderr).splitlines() if ln.strip()]
    return bad


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextlib.contextmanager
def scratch_cluster(pg_bin: Path) -> Iterator[str]:
    """A throwaway Postgres cluster on localhost; removed on exit."""
    d = Path(tempfile.mkdtemp(prefix="shasmi-drill-"))
    port = _free_port()
    user = "drill"
    try:
        _run([str(pg_bin / "initdb"), "-D", str(d / "data"), "-U", user, "--auth=trust", "-E", "UTF8"])
        _run(
            [
                str(pg_bin / "pg_ctl"),
                "-D",
                str(d / "data"),
                "-l",
                str(d / "log"),
                "-w",
                "start",
                "-o",
                f"-p {port} -k {d} -c listen_addresses=''",
            ]
        )
        dsn = f"host={d} port={port} user={user} dbname=postgres"
        _psql(dsn, "-c", "CREATE DATABASE shasmi_restore")
        yield f"host={d} port={port} user={user} dbname=shasmi_restore"
    finally:
        subprocess.run(  # noqa: S603
            [str(pg_bin / "pg_ctl"), "-D", str(d / "data"), "-m", "fast", "stop"],
            capture_output=True,
            check=False,
        )
        shutil.rmtree(d, ignore_errors=True)


def drill(dump: Path, pg_bin: Path, log: Path | None, source: str) -> int:
    """Restore into a scratch cluster, time it, record the result."""
    t0 = time.monotonic()
    with scratch_cluster(pg_bin) as target:
        t1 = time.monotonic()
        m, problems = restore(dump, target, [])
        t2 = time.monotonic()
    result = "pass (row counts, G01-G22, R1-R8)" if not problems else f"FAIL: {len(problems)} findings"
    row = drill_log_row(m, source, t2 - t1, t2 - t0, result)
    print("\n".join(problems) if problems else "restore verified")
    print(row)
    if log:
        with log.open("a", encoding="utf-8") as f:
            f.write(row + "\n")
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    """CLI."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--s3")
    r = sub.add_parser("restore")
    r.add_argument("--dump", type=Path, required=True)
    r.add_argument("--login-role", action="append", default=[], help="NAME:ENV_VAR_WITH_PASSWORD")
    d = sub.add_parser("drill")
    d.add_argument("--dump", type=Path, required=True)
    d.add_argument("--pg-bin", type=Path, default=Path("/usr/lib/postgresql/16/bin"))
    d.add_argument("--log", type=Path)
    d.add_argument("--source", default="scratch")
    a = p.parse_args(argv)
    try:
        if a.cmd == "backup":
            m = backup(a.out, a.s3)
            print(f"{m.dump} sha256 {m.sha256} rows {sum(m.counts.values())} head {m.alembic_head}")
            return 0
        if a.cmd == "restore":
            roles = [(n, e) for n, _, e in (x.partition(":") for x in a.login_role)]
            _, problems = restore(a.dump, dsn_from_env("SHASMI_RESTORE_DSN"), roles)
            print("\n".join(problems) if problems else "restore verified")
            return 1 if problems else 0
        return drill(a.dump, a.pg_bin, a.log, a.source)
    except OpsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
