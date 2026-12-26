"""The live stack the frontend's end-to-end suite runs against (Sprint 2 S8): the local Supabase stack
(`supabase/config.jsonc`), a fresh database on it migrated to head, and `shasmi serve --profile cloud`,
`shasmi worker` and `shasmi relay` on that database. Nothing is mocked: sign-in, MFA, storage and jobs are
the real services, as docs/cloud-profile.md describes.

    .venv/bin/python tools/e2e_stack.py up         # prints KEY=VALUE lines for the suite (shasmi apps/e2e)
    .venv/bin/python tools/e2e_stack.py seed-perf  # one member and a 10,000-line BOQ for the perf test
    .venv/bin/python tools/e2e_stack.py restore-drill  # after the suite: back up its database, restore
                                                       # into a fresh PG17 + pgvector, check, log the drill
    .venv/bin/python tools/e2e_stack.py down       # stops the three processes (Supabase keeps running)

Local only: the database is a throwaway on the loopback stack, passwords are random per run and the
keys come from `supabase status` each time, never from the repo.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".e2e"  # gitignored: pids, logs, env
DB = "shasmi_e2e"
SKIP = "vector,logflare,imgproxy,postgres-meta,supavisor,realtime,studio,edge-runtime"
PROCS = ("serve", "worker", "relay")
# Cloudflare Turnstile's always-pass test keys (developers.cloudflare.com/turnstile/troubleshooting/testing):
# the local stack's CAPTCHA (supabase/config.jsonc) accepts the dummy token they produce. Where the
# machine can't reach Cloudflare, SUPABASE_AUTH_CAPTCHA_ENABLED=false starts the stack without it.
TURNSTILE_TEST_SECRET = "1x0000000000000000000000000000000AA"  # noqa: S105 - Cloudflare's public test secret
TURNSTILE_TEST_SITE_KEY = "1x00000000000000000000AA"


def _captcha_on() -> bool:
    return os.environ.get("SUPABASE_AUTH_CAPTCHA_ENABLED", "true").lower() != "false"


def _run(*cmd: str, env: dict[str, str] | None = None) -> str:
    out = subprocess.run(cmd, cwd=ROOT, env=env, check=True, capture_output=True, text=True)  # noqa: S603
    return out.stdout


def _status() -> dict[str, str] | None:
    cli = shutil.which("supabase")
    if cli is None:
        raise SystemExit("install the Supabase CLI (docs/cloud-profile.md, Local stack)")
    out = subprocess.run([cli, "status", "-o", "json"], cwd=ROOT, capture_output=True, text=True, check=False)  # noqa: S603
    start = out.stdout.find("{")
    if out.returncode != 0 or start < 0:
        return None
    found: dict[str, str] = json.JSONDecoder().raw_decode(out.stdout[start:])[0]
    return found


def _psql(sql: str, db: str = "postgres") -> None:
    env = os.environ | {"PGPASSWORD": "postgres"}
    _run(
        "psql",
        "-q",
        "-v",
        "ON_ERROR_STOP=1",
        "-h",
        "127.0.0.1",
        "-p",
        "54322",
        "-U",
        "postgres",
        "-d",
        db,
        "-c",
        sql,
        env=env,
    )


def _wait(url: str, seconds: float = 30) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            _Client()(url)
            return
        except OSError:
            time.sleep(0.3)
    raise SystemExit(f"{url} did not answer within {seconds} s (see {STATE}/serve.log)")


def up(port: int) -> dict[str, str]:
    """Start everything; returns the variables the suite needs."""
    down()
    st = _status()
    if st is None:
        captcha = {"SHASMI_TURNSTILE_SECRET": TURNSTILE_TEST_SECRET}
        _run("supabase", "start", "-x", SKIP, env=os.environ | captcha)
        st = _status()
    if st is None:
        raise SystemExit("supabase start did not bring the stack up")
    STATE.mkdir(exist_ok=True)
    _psql(f"DROP DATABASE IF EXISTS {DB} WITH (FORCE)")
    _psql(f"CREATE DATABASE {DB}")
    # Supabase's postgres login is CREATEROLE, not superuser: PG16+ needs createrole_self_grant
    # (docs/cloud-profile.md).
    mig = os.environ | {
        "PGOPTIONS": "-c createrole_self_grant=set,inherit",
        "SHASMI_MIGRATE_DSN": f"postgresql+psycopg://postgres:postgres@127.0.0.1:54322/{DB}",
    }
    _run(str(ROOT / ".venv/bin/alembic"), "-c", "alembic.ini", "upgrade", "head", env=mig)
    password = "e2e-" + secrets.token_hex(16)
    for role, group in (("shasmi_api_e2e", "shasmi_app"), ("shasmi_worker_e2e", "shasmi_worker")):
        _psql(
            # names are the constants above and the password is generated here: nothing from input
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN "  # noqa: S608
            f"CREATE ROLE {role} LOGIN IN ROLE {group}; END IF; END $$; "
            f"ALTER ROLE {role} PASSWORD '{password}'",
            DB,
        )
    env = os.environ | {
        "PYTHONPATH": str(ROOT / "src"),
        "SHASMI_DB_DSN": f"postgresql+psycopg://shasmi_api_e2e@127.0.0.1:54322/{DB}",
        "SHASMI_DB_PASSWORD": password,
        "SHASMI_WORKER_DB_DSN": f"postgresql+psycopg://shasmi_worker_e2e@127.0.0.1:54322/{DB}",
        "SHASMI_WORKER_DB_PASSWORD": password,
        "SHASMI_SUPABASE_URL": st["API_URL"],
        "SHASMI_STORAGE_BUCKET": "shasmi",
        "SHASMI_STORAGE_ENDPOINT": st["STORAGE_S3_URL"],
        "SHASMI_STORAGE_REGION": st["S3_PROTOCOL_REGION"],
        "SHASMI_STORAGE_ACCESS_KEY_ID": st["S3_PROTOCOL_ACCESS_KEY_ID"],
        "SHASMI_STORAGE_SECRET_ACCESS_KEY": st["S3_PROTOCOL_ACCESS_KEY_SECRET"],
        "SHASMI_SMTP_HOST": "127.0.0.1",
        "SHASMI_SMTP_PORT": os.environ.get("SHASMI_LOCAL_SMTP_PORT", "54325"),
        "SHASMI_SMTP_TLS": "none",
        "SHASMI_SMTP_FROM": "Shasmi <no-reply@shasmi.test>",
        "SHASMI_SESSION_SECRET": secrets.token_hex(32),
    }
    py = str(ROOT / ".venv/bin/python")
    args = {
        "serve": ["serve", "--profile", "cloud", "--port", str(port)],
        "worker": ["worker", "--idle", "0.3"],
        "relay": ["relay"],
    }
    for name in PROCS:
        log = (STATE / f"{name}.log").open("w")
        p = subprocess.Popen(  # noqa: S603 - our own venv python and fixed arguments
            [py, "-m", "shasmi.cli", *args[name]],
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        (STATE / f"{name}.pid").write_text(str(p.pid))
    _wait(f"http://127.0.0.1:{port}/health")
    out = {
        "E2E_API_PORT": str(port),
        "E2E_SUPABASE_URL": st["API_URL"],
        "E2E_ANON_KEY": st["PUBLISHABLE_KEY"],
        "E2E_ADMIN_DSN": f"postgresql://postgres@127.0.0.1:54322/{DB}",  # perf seeding and the restore drill
        "E2E_TURNSTILE_SITE_KEY": TURNSTILE_TEST_SITE_KEY if _captcha_on() else "",
    }
    (STATE / "env").write_text("".join(f"{k}={v}\n" for k, v in out.items()))
    return out


class _Client:
    """JSON over loopback http that keeps the session cookie itself (it is Secure, so a cookie jar would
    not send it over plain http; browsers treat localhost as secure)."""

    def __init__(self) -> None:
        self.cookie = ""
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def __call__(self, url: str, body: object = None, **headers: str) -> object:
        data = None if body is None else json.dumps(body).encode()
        h = {"Content-Type": "application/json", **headers} | ({"Cookie": self.cookie} if self.cookie else {})
        req = urllib.request.Request(url, data=data, headers=h)  # noqa: S310 - loopback http URLs built here
        with self.opener.open(req, timeout=30) as r:
            for c in r.headers.get_all("Set-Cookie") or []:
                self.cookie = c.split(";", 1)[0]
            return json.loads(r.read() or b"null")


def seed_perf(items: int) -> dict[str, str]:
    """A company with one estimator (every edit key, company-wide, no approvals so no MFA) and a project of
    `items` worksheet items, seeded like the S1 perf test and then priced by a RECALC job through the
    worker."""
    from sqlalchemy import create_engine, text  # noqa: PLC0415 - .venv only

    sys.path[:0] = [str(ROOT), str(ROOT / "src")]
    seed = importlib.import_module("tests.integration.test_boq_perf")  # one copy of the seed SQL
    kit = importlib.import_module("tests.integration.api_kit")
    env = dict(line.split("=", 1) for line in (STATE / "env").read_text().splitlines())
    st = _status() or {}
    run = secrets.token_hex(4)
    email, password, code = f"perf-{run}@e2e.test", "e2e-" + secrets.token_hex(12), f"perf-{run}"
    call = _Client()
    sub = call(
        f"{env['E2E_SUPABASE_URL']}/auth/v1/signup",
        {"email": email, "password": password},
        apikey=st["PUBLISHABLE_KEY"],
    )
    sub_id = str(sub["user"]["id"])  # type: ignore[index]
    org, user, role, project = (str(uuid) for uuid in (_uuid(), _uuid(), _uuid(), _uuid()))
    eng = create_engine(f"postgresql+psycopg://postgres:postgres@127.0.0.1:54322/{DB}")

    def sql(stmt: str, **p: object) -> None:
        with eng.begin() as c:
            c.execute(text("SET search_path = shasmi, extensions"))
            c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": org})
            c.execute(text(stmt), p)

    sql(
        "INSERT INTO orgs (id, name, currency, slug) VALUES (:o, 'Perf Contracting', 'AED', :s)",
        o=org,
        s=code,
    )
    sql("INSERT INTO org_settings (org_id) VALUES (:o)", o=org)
    sql("INSERT INTO users (id, email, name) VALUES (:u, :e, 'Perf Estimator')", u=user, e=email)
    sql(
        "INSERT INTO user_identities (idp_subject, user_id, provider, linked_at) "
        "VALUES (:s, :u, 'supabase', now())",
        s=sub_id,
        u=user,
    )
    sql(
        "INSERT INTO org_memberships (org_id, user_id, org_role, status, joined_at) "
        "VALUES (:o, :u, 'MEMBER', 'ACTIVE', now())",
        o=org,
        u=user,
    )
    sql(
        "INSERT INTO roles (id, org_id, key, name, audience) VALUES (:r, :o, 'PERF', 'Perf', 'INTERNAL')",
        r=role,
        o=org,
    )
    for key in (*kit.ALL_EDIT, "cost.net.read"):
        sql(
            "INSERT INTO role_permissions (role_id, permission_key, org_id) VALUES (:r, :p, :o) "
            "ON CONFLICT DO NOTHING",
            r=role,
            p=key,
            o=org,
        )
    sql(
        "INSERT INTO role_assignments "
        "(id, org_id, user_id, role_id, scope_kind, scope_id, granted_by, reason) "
        "VALUES (:g, :o, :u, :r, 'ORG', :o, :u, 'e2e perf')",
        g=str(_uuid()),
        o=org,
        u=user,
        r=role,
    )
    sql(
        "INSERT INTO projects (id, org_id, code, name, currency) "
        "VALUES (:p, :o, 'PERF-10K', '10,000-line tender', "
        "'AED')",
        p=project,
        o=org,
    )
    # The bill and the recalculation go through the API as the estimator; levels, items and lines in bulk.
    api = f"http://127.0.0.1:{env['E2E_API_PORT']}"
    tok = call(
        f"{env['E2E_SUPABASE_URL']}/auth/v1/token?grant_type=password",
        {"email": email, "password": password},
        apikey=st["PUBLISHABLE_KEY"],
    )
    call(
        f"{api}/v1/session",
        {"access_token": tok["access_token"], "company": code},  # type: ignore[index]
        **{"Idempotency-Key": secrets.token_hex(8)},
    )
    csrf = str(call(f"{api}/v1/session")["csrf_token"])  # type: ignore[index]
    pp = f"{api}/v1/orgs/{org}/projects/{project}"
    write = {"X-CSRF-Token": csrf}
    bill = call(
        f"{pp}/bills",
        {"description": "Bill 1", "ref_code": "B1"},
        **write,
        **{"Idempotency-Key": secrets.token_hex(8)},
    )
    bill_id = str(bill["node"]["id"])  # type: ignore[index]
    args = {"o": org, "p": project, "bill": bill_id, "bill_path": bill_id.replace("-", "")}
    sql(seed._SEED, **args)
    sql(seed._ITEMS, **args, n=items)
    sql(seed._LINES, **args, n=items)
    sql("ANALYZE boq_nodes, boq_worksheet_lines, project_resources")
    job = call(
        f"{pp}/recalculations", {"reason": "IMPORT"}, **write, **{"Idempotency-Key": secrets.token_hex(8)}
    )
    for _ in range(600):
        state = call(f"{pp}/jobs/{job['id']}")  # type: ignore[index]
        if state["status"] in ("DONE", "FAILED", "DEAD"):  # type: ignore[index]
            break
        time.sleep(0.5)
    if state["status"] != "DONE":  # type: ignore[index]
        raise SystemExit(f"recalculation {state}")
    return {
        "E2E_PERF_COMPANY": code,
        "E2E_PERF_EMAIL": email,
        "E2E_PERF_PASSWORD": password,
        "E2E_PERF_PROJECT": project,
        "E2E_PERF_ITEMS": str(items),
    }


PG_IMAGE = "pgvector/pgvector:pg17"  # same major as the local Supabase stack, with pgvector
PG_NAME, PG_PORT = "shasmi-restore-drill", 55433


def restore_drill(log: Path | None) -> int:
    """Back up the suite's database with ops/db/dbops.py, restore it into a new PG17 + pgvector server
    (Docker),
    run dbops' checks (row counts, db-gate G01-G22, ops_gate R1-R8) and compare every project's totals and the
    audit trail with the source. Postgres client tools come from the same image (pg_dump must not be older
    than the server: https://www.postgresql.org/docs/17/app-pgdump.html)."""
    sys.path[:0] = [str(ROOT / "ops" / "db"), str(ROOT / "src")]
    dbops = importlib.import_module("dbops")
    import psycopg  # noqa: PLC0415

    work = Path(f"/tmp/shasmi-drill-{secrets.token_hex(4)}")  # noqa: S108 - shared with the container
    work.mkdir()
    password = secrets.token_hex(16)
    subprocess.run(["docker", "rm", "-f", PG_NAME], capture_output=True, check=False)  # noqa: S603, S607
    _run(
        "docker",
        "run",
        "-d",
        "--name",
        PG_NAME,
        "--network",
        "host",
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "-e",
        f"PGPORT={PG_PORT}",
        "-v",
        "/tmp:/tmp",  # noqa: S108 - dbops and ops_gate hand psql files there; the container is loopback only
        "-v",
        f"{ROOT}:{ROOT}:ro",
        PG_IMAGE,
    )
    bins = work / "bin"
    bins.mkdir()
    for tool in ("pg_dump", "pg_restore", "psql"):
        w = bins / tool
        w.write_text(f'#!/bin/sh\nexec docker exec -i -e PGPASSWORD "{PG_NAME}" {tool} "$@"\n')
        w.chmod(0o755)
    os.environ["PATH"] = f"{bins}:{os.environ['PATH']}"
    target = f"host=127.0.0.1 port={PG_PORT} user=postgres dbname=postgres"
    for _ in range(60):
        if (
            subprocess.run(  # noqa: S603 - fixed docker arguments
                ["docker", "exec", PG_NAME, "pg_isready", "-h", "127.0.0.1", "-p", str(PG_PORT)],  # noqa: S607
                capture_output=True,
                check=False,
            ).returncode
            == 0
        ):
            break
        time.sleep(0.5)
    source = f"host=127.0.0.1 port=54322 user=postgres dbname={DB}"
    os.environ |= {"SHASMI_BACKUP_DSN": source, "PGPASSWORD": "postgres"}
    t0 = time.monotonic()
    m = dbops.backup(work, None)
    q_totals = "SELECT id::text, gross_total::text, net_total::text FROM shasmi.projects ORDER BY id"
    q_nodes = "SELECT count(*), sum(gross_total)::text FROM shasmi.boq_nodes"
    q_audit = (
        "SELECT count(*), md5(string_agg(encode(hash, 'hex'), ',' ORDER BY id)) FROM shasmi.audit_events"
    )

    def facts(dsn: str) -> list[object]:
        with psycopg.connect(dsn) as c:
            return [c.execute(q).fetchall() for q in (q_totals, q_nodes, q_audit)]

    before = facts(source)
    os.environ["PGPASSWORD"] = password
    os.environ["SHASMI_DRILL_LOGIN"] = secrets.token_hex(16)
    t1 = time.monotonic()
    m, problems = dbops.restore(work / m.dump, target, [("shasmi_api_drill", "SHASMI_DRILL_LOGIN")])
    restore_s, total_s = time.monotonic() - t1, time.monotonic() - t0
    after = facts(target)
    if after != before:
        problems.append(f"business data differs after restore: {before} vs {after}")
    subprocess.run(["docker", "rm", "-f", PG_NAME], capture_output=True, check=False)  # noqa: S603, S607
    gates = "pass (row counts, G01-G22, R1-R8, project totals, audit trail)" if not problems else "FAIL"
    row = dbops.drill_log_row(
        m, f"S8 e2e suite database (Supabase local PG17) -> {PG_IMAGE}", restore_s, total_s, gates
    )
    if log is not None:
        with log.open("a", encoding="utf-8") as f:
            f.write(row + "\n")
    sys.stdout.write(row + "\n" + "".join(f"problem: {p}\n" for p in problems))
    sys.stdout.write("restore verified\n" if not problems else "do not switch: restore NOT verified\n")
    return 0 if not problems else 1


def _uuid() -> object:
    import uuid  # noqa: PLC0415

    return uuid.uuid4()


def down() -> None:
    """Stop the processes `up` started (by their saved process groups)."""
    for name in PROCS:
        pid = STATE / f"{name}.pid"
        if pid.exists():
            try:
                os.killpg(int(pid.read_text()), signal.SIGTERM)
            except (ProcessLookupError, ValueError):
                pass
            pid.unlink()


def main() -> int:
    """Command line: up or down."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("command", choices=["up", "seed-perf", "restore-drill", "down"])
    ap.add_argument("--log", type=Path, help="restore-drill: append the row to this drill log")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--items", type=int, default=10_000)
    a = ap.parse_args()
    if a.command == "down":
        down()
        return 0
    if a.command == "restore-drill":
        return restore_drill(a.log)
    out = seed_perf(a.items) if a.command == "seed-perf" else up(a.port)
    for k, v in out.items():
        sys.stdout.write(f"{k}={v}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
