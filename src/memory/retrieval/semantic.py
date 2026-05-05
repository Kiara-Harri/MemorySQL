"""SemanticRetriever — top-K memories by cosine distance over the HNSW index."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from memory.embedding import Embedder
from memory.exceptions import MemorySQLError
from memory.types import MemoryType


class SemanticRetriever:
    """Top-K memories by cosine distance over the HNSW index."""

    def __init__(self, connection: Any, embedder: Embedder) -> None:
        """Bind to a psycopg connection and the embedder used at write time."""
        self._conn = connection
        self._embedder = embedder

    def retrieve(
        self,
        query: str,
        user_id: UUID,
        top_k: int,
        memory_type: MemoryType | None = None,
    ) -> list[dict[str, Any]]:
        """Return top-K memories for `query` ranked by cosine similarity."""
        query_vector = self._embedder.embed(query)

        base_sql = (
            "SELECT id, user_id, content, memory_type, embedding, "
            "       embedding_model, created_at, last_accessed_at, "
            "       access_count, consolidated_into_id, "
            "       consolidated_from_ids, confidence "
            "FROM memories "
            "WHERE user_id = %s"
        )

        if memory_type is None:
            sql = base_sql + " ORDER BY embedding <=> %s::vector LIMIT %s"
            params: tuple[Any, ...] = (user_id, query_vector, top_k)
        else:
            sql = (
                base_sql
                + " AND memory_type = %s ORDER BY embedding <=> %s::vector LIMIT %s"
            )
            params = (user_id, memory_type.value, query_vector, top_k)

        try:
            with self._conn.cursor(row_factory=dict_row) as cur:
                cur.execute(sql, params)
                return list(cur.fetchall())
        except psycopg.Error as exc:
            raise MemorySQLError(f"semantic retrieve failed: {exc}") from exc
