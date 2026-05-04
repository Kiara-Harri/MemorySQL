"""Domain types for memoryauth.

Mirrors the `users` table from migration 0002. Kept as a plain dataclass
(not frozen) because `last_login_at` is updated in-place during the OAuth
callback flow before the object is returned to the caller. The `User`
object is the only verified source of truth for `user_id` downstream;
callers should treat it as read-only after authentication completes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass
class User:
    """Authenticated application user — one row in the `users` table."""

    id: UUID
    email: str | None
    name: str | None
    created_at: datetime
    last_login_at: datetime | None
