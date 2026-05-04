"""User CRUD against the `users` and `external_identities` tables.

Three operations:

  - get_by_id                fetch a user row by primary key
  - upsert_by_external_id    insert or update users + external_identities
                             atomically; the workhorse of the OAuth callback
  - delete                   v1.5 — cascades through every owned row

Every function takes a `psycopg.Connection` so the caller controls the
transaction boundary. Phase 4 fills the bodies.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from memoryauth.exceptions import UserNotFoundError
from memoryauth.types import User

_USER_COLUMNS = "id, email, name, created_at, last_login_at"


def _row_to_user(row: tuple[Any, ...]) -> User:
    return User(
        id=row[0],
        email=row[1],
        name=row[2],
        created_at=row[3],
        last_login_at=row[4],
    )


def get_by_id(user_id: UUID, conn: psycopg.Connection) -> User | None:
    """Fetch a user row by primary key; return None if no row matches."""
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE id = %s",
            (user_id,),
        )
        row = cur.fetchone()

    if row is None:
        return None
    return _row_to_user(row)


def upsert_by_external_id(
    provider: str,
    external_id: str,
    email: str | None,
    name: str | None,
    conn: psycopg.Connection,
) -> User:
    """Insert or update users + external_identities atomically; return the internal User."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT user_id FROM external_identities "
            "WHERE provider = %s AND external_id = %s",
            (provider, external_id),
        )
        identity_row = cur.fetchone()

        if identity_row is not None:
            user_id = identity_row[0]
            cur.execute(
                "UPDATE users "
                "SET last_login_at = NOW(), "
                "    email = COALESCE(%s, email), "
                "    name  = COALESCE(%s, name) "
                "WHERE id = %s",
                (email, name, user_id),
            )
        else:
            cur.execute(
                "INSERT INTO users (email, name, last_login_at) "
                "VALUES (%s, %s, NOW()) RETURNING id",
                (email, name),
            )
            inserted = cur.fetchone()
            assert inserted is not None  # RETURNING id always yields one row
            user_id = inserted[0]
            cur.execute(
                "INSERT INTO external_identities (user_id, provider, external_id) "
                "VALUES (%s, %s, %s)",
                (user_id, provider, external_id),
            )

        cur.execute(
            f"SELECT {_USER_COLUMNS} FROM users WHERE id = %s",
            (user_id,),
        )
        final_row = cur.fetchone()
        assert final_row is not None  # row was just inserted/updated above
        # C5: construct a fresh User from the SELECT — no mutation of any prior instance.
        return _row_to_user(final_row)


def delete(user_id: UUID, conn: psycopg.Connection) -> None:
    """Delete the user; FK CASCADE removes all owned data. v1.5."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
        if cur.rowcount == 0:
            raise UserNotFoundError(f"No user with id {user_id}")
