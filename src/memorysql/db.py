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

from pathlib import Path
from typing import Any


def get_connection(dsn: str | None = None) -> Any:
    """Open a psycopg 3 connection with the pgvector adapter registered.

    `dsn=None` falls back to the `MEMORYSQL_DSN` environment variable.
    Return type is `Any` for now because exposing `psycopg.Connection` in
    the public API would leak the dependency into user code; Phase 3
    decides whether to wrap it in a typed alias or expose the raw type.
    """
    raise NotImplementedError("Phase 4 build")


def apply_migrations(connection: Any, migrations_dir: Path | None = None) -> None:
    """Apply every migration in `migrations_dir` (default: ./migrations) in order.

    Idempotent — re-running on an already-migrated database is a no-op.
    Wraps each migration in its own transaction; on failure, raises
    `MigrationError` from `memorysql.exceptions`.
    """
    raise NotImplementedError("Phase 4 build")
