"""Real Postgres 16 for platform tests. Set SHASMI_TEST_DSN (same form as `make gates-db`:
user@host:port/db, superuser, throwaway server with pgvector). Without it these tests are skipped.

A fresh database is created per test session, migrated with Alembic, and a login role in shasmi_app
is used for the app (no BYPASSRLS, not the owner). Seeding runs as the superuser.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Connection, Engine, create_engine, make_url, text

from shasmi.platform.db.engine import DbConfig, make_engine, make_sessions
from shasmi.platform.uow import Caller, PrincipalCache, Runtime
from shasmi.ports.fakes import FakeClock

ROOT = Path(__file__).resolve().parents[2]
APP_ROLE = "shasmi_api_it"
WORKER_ROLE = "shasmi_worker_it"
APP_PASSWORD = "it-only-" + uuid.uuid4().hex  # random per run; throwaway server


def _base_url() -> str | None:
    dsn = os.environ.get("SHASMI_TEST_DSN")
    return f"postgresql+psycopg://{dsn}" if dsn else None


@pytest.fixture(scope="session")
def admin_engine() -> Iterator[Engine]:
    base = _base_url()
    if base is None:
        pytest.skip("SHASMI_TEST_DSN not set")
    url = make_url(base)
    name = "shasmi_it_" + uuid.uuid4().hex[:10]
    root = create_engine(url, isolation_level="AUTOCOMMIT")
    with root.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))  # name is generated above, never input
    db_url = url.set(database=name)
    env = os.environ | {"SHASMI_MIGRATE_DSN": db_url.render_as_string(hide_password=False)}
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
    )
    eng = create_engine(db_url)
    with eng.begin() as c:  # roles are cluster-wide; 0001 created shasmi_app
        if not c.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": APP_ROLE}).first():
            c.execute(text(f"CREATE ROLE {APP_ROLE} LOGIN IN ROLE shasmi_app"))
        c.execute(text(f"ALTER ROLE {APP_ROLE} PASSWORD '{APP_PASSWORD}'"))
        if not c.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": WORKER_ROLE}).first():
            c.execute(text(f"CREATE ROLE {WORKER_ROLE} LOGIN IN ROLE shasmi_worker"))
        c.execute(text(f"ALTER ROLE {WORKER_ROLE} PASSWORD '{APP_PASSWORD}'"))  # servers without trust auth
    yield eng
    eng.dispose()
    with root.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    root.dispose()


@pytest.fixture(scope="session")
def app_engine(admin_engine: Engine) -> Iterator[Engine]:
    url = admin_engine.url.set(username=APP_ROLE, password=APP_PASSWORD)
    eng = make_engine(DbConfig(url.render_as_string(hide_password=False), pool_size=4, max_overflow=2))
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def worker_engine(admin_engine: Engine) -> Iterator[Engine]:
    url = admin_engine.url.set(username=WORKER_ROLE, password=APP_PASSWORD)
    eng = make_engine(DbConfig(url.render_as_string(hide_password=False), pool_size=2, max_overflow=1))
    yield eng
    eng.dispose()


@dataclass
class World:
    """One org seeded as superuser: users, roles, projects, units."""

    admin: Engine
    org: uuid.UUID = field(default_factory=uuid.uuid4)
    users: dict[str, uuid.UUID] = field(default_factory=dict)
    roles: dict[str, uuid.UUID] = field(default_factory=dict)
    projects: dict[str, uuid.UUID] = field(default_factory=dict)

    @property
    def slug(self) -> str:
        """The org's company code (sign-in is for one company, migration 0011)."""
        return f"it-{self.org.hex[:12]}"

    def sql(self, stmt: str, **params: object) -> None:
        with self.admin.begin() as c:
            c.execute(text("SET search_path = shasmi, extensions"))
            # as in the app: the change-log trigger bumps orgs.authz_epoch under RLS, so bind the org
            c.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(self.org)})
            c.execute(text(stmt), params)

    def user(self, name: str, status: str = "ACTIVE", org_role: str = "MEMBER") -> uuid.UUID:
        uid = uuid.uuid4()
        self.users[name] = uid
        self.sql(
            "INSERT INTO users (id, email, name) VALUES (:id, :e, :n)", id=uid, e=f"{name}@it.test", n=name
        )
        self.sql(
            "INSERT INTO user_identities (idp_subject, user_id, provider, linked_at) "
            "VALUES (:s, :u, 'supabase', now())",
            s=f"sub-{uid}",
            u=uid,
        )
        self.sql(
            "INSERT INTO org_memberships (org_id, user_id, org_role, status, joined_at) "
            "VALUES (:o, :u, :r, :s, now())",  # joined now: inside the MFA enrolment grace (0014)
            o=self.org,
            u=uid,
            r=org_role,
            s=status,
        )
        return uid

    def role(self, key: str, *perms: str, audience: str = "INTERNAL") -> uuid.UUID:
        rid = uuid.uuid4()
        self.roles[key] = rid
        self.sql(
            "INSERT INTO roles (id, org_id, key, name, audience) VALUES (:id, :o, :k, :k, :a)",
            id=rid,
            o=self.org,
            k=key,
            a=audience,
        )
        for p in perms:
            self.sql(
                "INSERT INTO role_permissions (role_id, permission_key, org_id) VALUES (:r, :p, :o)",
                r=rid,
                p=p,
                o=self.org,
            )
        return rid

    def project(self, code: str, unit: uuid.UUID | None = None) -> uuid.UUID:
        pid = uuid.uuid4()
        self.projects[code] = pid
        self.sql(
            "INSERT INTO projects (id, org_id, code, name, currency, unit_id) "
            "VALUES (:id, :o, :c, :c, 'AED', :u)",
            id=pid,
            o=self.org,
            c=code,
            u=unit,
        )
        return pid

    def unit(self, path: str) -> uuid.UUID:
        uid = uuid.uuid4()
        self.sql(
            "INSERT INTO org_units (id, org_id, path, name) "
            "VALUES (:id, :o, CAST(:p AS extensions.ltree), :p)",
            id=uid,
            o=self.org,
            p=path,
        )
        return uid

    def grant(
        self, user: str, role: str, kind: str, scope: uuid.UUID, valid_until: datetime | None = None
    ) -> uuid.UUID:
        gid = uuid.uuid4()
        self.sql(
            "INSERT INTO role_assignments (id, org_id, user_id, role_id, scope_kind, scope_id, "
            "valid_from, valid_until, "
            "granted_by, reason) VALUES (:id, :o, :u, :r, :k, :s, :f, :v, :u, 'test')",
            id=gid,
            o=self.org,
            u=self.users[user],
            r=self.roles[role],
            k=kind,
            s=scope,
            f=NOW,  # granted at the app clock's start: grants are live by the app's clock, not now()
            v=valid_until,
        )
        return gid


@pytest.fixture
def world(admin_engine: Engine) -> World:
    w = World(admin_engine)
    w.sql("INSERT INTO orgs (id, name, currency, slug) VALUES (:o, 'it org', 'AED', :s)", o=w.org, s=w.slug)
    w.sql("INSERT INTO org_settings (org_id) VALUES (:o)", o=w.org)
    return w


# The app clock starts at the real time of this run. The app checks grant, delegation and MFA exception
# expiry by this clock (passed into the queries); RLS functions still read Postgres now(), the database
# server's clock, which no fake can move, so a fixed date here would fail once real time passed it.
NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def rt(app_engine: Engine, clock: FakeClock) -> Runtime:
    return Runtime(make_sessions(app_engine), clock, PrincipalCache())


def caller(world: World, name: str, **kw: object) -> Caller:
    return Caller(world.org, world.users[name], **kw)  # type: ignore[arg-type]


def as_app(conn: Connection, org: uuid.UUID, user: uuid.UUID) -> None:
    """Bind a raw connection like the app does (for direct-RLS assertions)."""
    conn.execute(
        text("SELECT set_config('app.org_id', :o, true), set_config('app.user_id', :u, true)"),
        {"o": str(org), "u": str(user)},
    )
