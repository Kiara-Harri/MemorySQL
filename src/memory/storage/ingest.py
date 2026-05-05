"""IngestService — single entry point for all writes to sessions / messages / memories."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from memory.embedding import Embedder
from memory.exceptions import MemorySQLError
from memory.types import MemoryType


class IngestService:
    """Single entry point for every write to sessions / messages / memories.

    Stamps `memories.embedding_model` from the embedder's `name` attribute
    on every insert.
    """

    def __init__(self, connection: Any, embedder: Embedder) -> None:
        """Bind to a psycopg connection and a configured embedder."""
        self._conn = connection
        self._embedder = embedder

    def insert_session(self, user_id: UUID) -> UUID:
        """Create a new session row; returns its id."""
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO sessions (user_id) VALUES (%s) RETURNING id",
                    (user_id,),
                )
                row = cur.fetchone()
            self._conn.commit()
        except psycopg.Error as exc:
            self._conn.rollback()
            raise MemorySQLError(f"insert_session failed: {exc}") from exc

        if row is None:
            raise MemorySQLError("insert_session returned no row")
        return row[0]

    def insert_message(self, session_id: UUID, role: str, content: str) -> UUID:
        """Append a message under a session; returns its id."""
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO messages (session_id, role, content) "
                    "VALUES (%s, %s, %s) RETURNING id",
                    (session_id, role, content),
                )
                row = cur.fetchone()
            self._conn.commit()
        except psycopg.Error as exc:
            self._conn.rollback()
            raise MemorySQLError(f"insert_message failed: {exc}") from exc

        if row is None:
            raise MemorySQLError("insert_message returned no row")
        return row[0]

    def insert_memory(
        self,
        user_id: UUID,
        content: str,
        memory_type: MemoryType,
        *,
        confidence: int = 1,
        consolidated_from_ids: list[UUID] | None = None,
    ) -> UUID:
        """Embed, then insert a memory; returns its id.

        Embedder errors propagate as `EmbedderError` (already wrapped by
        the embedder). psycopg errors are wrapped in `MemorySQLError`.
        """
        embedding_vector = self._embedder.embed(content)

        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO memories ("
                    "    user_id, content, memory_type, embedding,"
                    "    embedding_model, confidence, consolidated_from_ids"
                    ") VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                    (
                        user_id,
                        content,
                        memory_type.value,
                        embedding_vector,
                        self._embedder.name,
                        confidence,
                        consolidated_from_ids,
                    ),
                )
                row = cur.fetchone()
            self._conn.commit()
        except psycopg.Error as exc:
            self._conn.rollback()
            raise MemorySQLError(f"insert_memory failed: {exc}") from exc

        if row is None:
            raise MemorySQLError("insert_memory returned no row")
        return row[0]
