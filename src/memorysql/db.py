"""Database connection management — psycopg 3 + pgvector adapter.

Thin module: opening connections, applying migrations. The retrieval
services in `memorysql.core` and the workers in `memorysql.workers`
each take a connection (or a connection factory) and own their own
queries. This module does not implement query logic.

Phase 4 will decide whether to expose a connection pool, a context
manager factory, or both. For Phase 2, the surface is minimal stubs
with type hints.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import psycopg
from pgvector.psycopg import register_vector

from memorysql.exceptions import MemorySQLError, MigrationError


def get_connection(dsn: str | None = None) -> Any:
    """Open a psycopg 3 connection with the pgvector adapter registered.

    `dsn=None` falls back to the `MEMORYSQL_DSN` environment variable.
    Return type is `Any` for now because exposing `psycopg.Connection` in
    the public API would leak the dependency into user code; Phase 3
    decides whether to wrap it in a typed alias or expose the raw type.
    """
    resolved_dsn = dsn if dsn is not None else os.environ.get("MEMORYSQL_DSN")
    if not resolved_dsn:
        raise MemorySQLError(
            "No DSN provided: pass `dsn=...` or set the MEMORYSQL_DSN environment variable."
        )

    connection = psycopg.connect(resolved_dsn, autocommit=False)
    register_vector(connection)
    return connection


def apply_migrations(connection: Any, migrations_dir: Path | None = None) -> None:
    """Apply every migration in `migrations_dir` (default: ./migrations) in order.

    Idempotent — re-running on an already-migrated database is a no-op.
    Wraps each migration in its own transaction; on failure, raises
    `MigrationError` from `memorysql.exceptions`.
    """
    target_dir = migrations_dir if migrations_dir is not None else (
        Path(__file__).parent.parent.parent / "migrations"
    )

    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE TABLE IF NOT EXISTS _schema_migrations ("
            "    filename TEXT PRIMARY KEY,"
            "    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()"
            ")"
        )
        cursor.execute("SELECT filename FROM _schema_migrations")
        applied_filenames = {row[0] for row in cursor.fetchall()}
    connection.commit()

    migration_files = sorted(f for f in target_dir.glob("*.sql") if not f.name.endswith("_down.sql"))

    for migration_path in migration_files:
        if migration_path.name in applied_filenames:
            continue

        sql_text = migration_path.read_text(encoding="utf-8")

        try:
            connection.execute(sql_text)
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO _schema_migrations (filename) VALUES (%s)",
                    (migration_path.name,),
                )
            connection.commit()
        except Exception as error:
            connection.rollback()
            raise MigrationError(
                f"Migration failed: {migration_path.name} — {error}"
            ) from error
