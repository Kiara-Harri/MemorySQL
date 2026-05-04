"""Domain types for memoryauth.

Mirrors the `users` table from migration 0002. Phase 4 made `User` frozen
because `users.upsert_by_external_id` now constructs a fresh `User` from a
SELECT after the upsert rather than mutating in place. This satisfies
constraint C5 — once `handle_callback` returns, the object cannot be
mutated by any downstream code path.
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
