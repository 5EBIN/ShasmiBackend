"""Alembic env. Manages only Shasmi's schemas; Supabase's auth/storage/realtime schemas are never touched."""

from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine, pool, text

OWNED_SCHEMAS = frozenset({"shasmi", "shasmi_priv"})
VERSION_TABLE_SCHEMA = "shasmi_migrations"  # kept apart so 0001 can create shasmi itself


def include_object(obj, name, type_, reflected, compare_to):  # type: ignore[no-untyped-def]
    """Autogenerate sees only Shasmi's schemas."""
    schema = getattr(obj, "schema", None) or getattr(getattr(obj, "table", None), "schema", None)
    return type_ != "table" or schema in OWNED_SCHEMAS


def include_name(name, type_, parent_names):  # type: ignore[no-untyped-def]
    """Reflect only Shasmi's schemas."""
    return type_ != "schema" or name in OWNED_SCHEMAS


def run() -> None:
    dsn = os.environ.get("SHASMI_MIGRATE_DSN")
    if not dsn:
        raise SystemExit("set SHASMI_MIGRATE_DSN (the shasmi_owner connection, direct, not the pooler)")
    engine = create_engine(dsn, poolclass=pool.NullPool)
    with engine.connect() as connection:
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {VERSION_TABLE_SCHEMA}"))
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=None,
            include_schemas=True,
            include_object=include_object,
            include_name=include_name,
            version_table_schema=VERSION_TABLE_SCHEMA,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("offline mode is not used; migrations run against a database")
run()
