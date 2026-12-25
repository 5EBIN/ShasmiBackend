"""Engine factory. The DSN is the RDS seam: Supabase Postgres, AWS RDS or the desktop's embedded Postgres.

Pool sizes are explicit (backend gate BK12) and the pool timeout is short, so a saturated pool answers
503 quickly instead of queueing requests for 30 s. In Supavisor/PgBouncer transaction mode psycopg's
prepared statements must be off (`prepare_threshold=None`), and only transaction-local settings are used.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

__all__ = ["DbConfig", "make_engine", "make_sessions"]


@dataclass(frozen=True, slots=True)
class DbConfig:
    """How to reach the database. `dsn` is a SQLAlchemy URL with the psycopg driver."""

    dsn: str
    pooler: Literal["direct", "transaction"] = "direct"
    pool_size: int = 10
    max_overflow: int = 5
    pool_timeout: float = 5.0
    statement_timeout_ms: int = 15_000
    application_name: str = "shasmi-api"
    password: str | None = None  # from SecretsPort; the DSN itself never carries one (ops README)


def make_engine(cfg: DbConfig) -> Engine:
    """Create the engine for the app login (a member of shasmi_app; never the owner or service_role)."""
    connect_args: dict[str, object] = {"application_name": cfg.application_name}
    if cfg.password:
        connect_args["password"] = cfg.password
    if cfg.pooler == "transaction":
        connect_args["prepare_threshold"] = None  # Supavisor transaction mode: no server-side prepares
    return create_engine(
        cfg.dsn,
        pool_size=cfg.pool_size,
        max_overflow=cfg.max_overflow,
        pool_timeout=cfg.pool_timeout,
        pool_pre_ping=True,
        connect_args=connect_args,
    )


def make_sessions(engine: Engine) -> sessionmaker[Session]:
    """Session factory: values stay readable after commit (backend checklist T1); no autoflush surprises."""
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
