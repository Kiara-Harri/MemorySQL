"""Unit tests for `memorysql.db` — connection guards and migration idempotency.

The DSN-error tests run unconditionally (no DB needed). The migration
test requires a live Postgres and skips when the `db_connection`
fixture skips (i.e. when `MEMORYSQL_TEST_DSN` is unset).
"""

from __future__ import annotations

from typing import Any

import pytest

from memorysql.db import apply_migrations, get_connection
from memorysql.exceptions import MemorySQLError


# ---------------------------------------------------------------------------
# DSN guards (always run, no DB required)
# ---------------------------------------------------------------------------


def test_get_connection_raises_without_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_connection(dsn=None) with no MEMORYSQL_DSN env var raises.

    Tests:  with the env var deleted and no argument, get_connection
            raises `MemorySQLError`.
    Covers: the fail-fast guard at the connection boundary — better a
            typed MemorySQLError than a psycopg "could not parse" deep
            in the driver.
    Edge cases: monkeypatch ensures the test is hermetic on machines
            that have MEMORYSQL_DSN exported in their shell.
    Why:    the documented configure(...) entry path depends on this
            error being raised; without it, users get a confusing
            psycopg traceback instead of a clear actionable message.
    """
    monkeypatch.delenv("MEMORYSQL_DSN", raising=False)

    with pytest.raises(MemorySQLError):
        get_connection(dsn=None)


def test_get_connection_raises_on_empty_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_connection(dsn='') raises MemorySQLError, not a psycopg error.

    Tests:  passing an empty string raises `MemorySQLError`.
    Covers: the boundary between "user-provided value present but
            empty" and "value missing" — both should fail fast with
            the same typed error.
    Edge cases: empty string is falsy and the guard uses `if not
            resolved_dsn`, so this is the precise empty-string path.
    Why:    callers may pass an env-var that exists but is unset to ""
            in CI; surfacing a `MemorySQLError` lets them recover with
            a single try/except instead of a driver-specific catch.
    """
    monkeypatch.delenv("MEMORYSQL_DSN", raising=False)

    with pytest.raises(MemorySQLError):
        get_connection(dsn="")


# ---------------------------------------------------------------------------
# Migration idempotency (requires live DB — skipped via db_connection fixture)
# ---------------------------------------------------------------------------


def test_apply_migrations_is_idempotent(db_connection: Any) -> None:
    """Running apply_migrations a second time is a no-op.

    Tests:  after a first apply, calling apply_migrations again does
            not raise and does not insert duplicate rows into
            `_schema_migrations`.
    Covers: the idempotency promise documented on apply_migrations —
            re-running on an already-migrated database is safe.
    Edge cases: the first apply may itself be a no-op if the
            db_connection fixture has already migrated; we capture the
            row count before the second call and compare.
    Why:    deployments and test runs both call apply_migrations
            unconditionally on startup; without idempotency, every
            second start would crash on duplicate-key errors against
            `_schema_migrations`.
    """
    with db_connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM _schema_migrations")
        row_count_before = cursor.fetchone()[0]

    apply_migrations(db_connection)

    with db_connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM _schema_migrations")
        row_count_after = cursor.fetchone()[0]

    assert row_count_after == row_count_before
