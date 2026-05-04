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

from uuid import UUID

import psycopg

from memoryauth.types import User


def get_by_id(user_id: UUID, conn: psycopg.Connection) -> User | None:
    """Fetch a user row by primary key; return None if no row matches."""
    raise NotImplementedError


def upsert_by_external_id(
    provider: str,
    external_id: str,
    email: str | None,
    name: str | None,
    conn: psycopg.Connection,
) -> User:
    """Insert or update users + external_identities atomically; return the internal User."""
    raise NotImplementedError


def delete(user_id: UUID, conn: psycopg.Connection) -> None:
    """Delete the user; FK CASCADE removes all owned data. v1.5."""
    raise NotImplementedError
