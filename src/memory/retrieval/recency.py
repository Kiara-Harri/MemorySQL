"""RecencyRetriever — last-N messages from a session via composite B-tree index."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from memory.exceptions import MemorySQLError


class RecencyRetriever:
    """Last-N messages from a session, served by composite B-tree index."""

    def __init__(self, connection: Any) -> None:
        """Bind to a psycopg connection."""
        self._conn = connection

    def retrieve(self, session_id: UUID, top_k: int) -> list[dict[str, Any]]:
        """Return the last `top_k` messages from `session_id`, newest first."""
        try:
            with self._conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT id, session_id, role, content, created_at "
                    "FROM messages "
                    "WHERE session_id = %s "
                    "ORDER BY created_at DESC "
                    "LIMIT %s",
                    (session_id, top_k),
                )
                return list(cur.fetchall())
        except psycopg.Error as exc:
            raise MemorySQLError(f"recency retrieve failed: {exc}") from exc
