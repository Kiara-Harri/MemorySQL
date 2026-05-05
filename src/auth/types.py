"""Domain types for the auth package.

Mirrors the `users` table from the schema. `User` is frozen because
`users.upsert_by_external_id` constructs a fresh `User` from a SELECT
after the upsert rather than mutating in place (constraint C5).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True)
class User:
    """Authenticated application user — one row in the `users` table."""

    id: UUID
    email: str | None
    name: str | None
    created_at: datetime
    last_login_at: datetime | None
