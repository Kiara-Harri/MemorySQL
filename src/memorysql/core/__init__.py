"""Core services — ingest + the three retrieval services.

Maps 1:1 onto the "Core services" subgraph in
`docs/architecture/component-diagram.md` Diagram 1:

    IngestService     — writes sessions / messages / memories;
                        stamps `embedding_model` on every memory row
    RecencyRetriever  — composite B-tree on (session_id, created_at DESC)
    SemanticRetriever — HNSW over memories.embedding (cosine distance)
    HybridRetriever   — HNSW over-fetch (LIMIT 50) + SQL CTE re-rank
                        (per plan §7); weights tunable via retrieve()

Every public method that touches psycopg wraps the driver's `Error`
hierarchy in `MemorySQLError` so callers never see a third-party
exception leak across the library boundary. Embedder failures are
already wrapped in `EmbedderError` by the embedder itself, so they
propagate untouched.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from memorysql.embedder import Embedder
from memorysql.exceptions import MemorySQLError
from memorysql.types import MemoryType


# Inner CTE over-fetch size for HybridRetriever. Pulled by HNSW in
# `O(log n)`; the outer re-rank then applies the weighted score and the
# user's `top_k`. 50 is the value baked into plan §7.
_HYBRID_CANDIDATE_POOL: int = 50


class IngestService:
    """Single entry point for every write to sessions / messages / memories.

    Stamps `memories.embedding_model` from the embedder's `name` attribute
    on every insert (iter 2 addition).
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
        # Embedder boundary — failures arrive as EmbedderError already.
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
        # Embedder boundary — failures arrive as EmbedderError already.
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


class HybridRetriever:
    """Recency-weighted semantic search via HNSW over-fetch + SQL CTE re-rank.

    Implements the pattern from plan §7: inner CTE pulls 50 candidates by
    pure semantic distance using the HNSW index (`O(log n)`); outer query
    re-ranks the 50 with the weighted score `semantic_weight * distance +
    recency_weight * normalised_age` and applies the final `LIMIT k`. The
    naive single `ORDER BY weighted-score` approach is rejected because it
    cannot use the HNSW index. Weights are tunable per call.
    """

    def __init__(self, connection: Any, embedder: Embedder) -> None:
        """Bind to a psycopg connection and the embedder used at write time."""
        self._conn = connection
        self._embedder = embedder

    def retrieve(
        self,
        query: str,
        user_id: UUID,
        top_k: int,
        *,
        semantic_weight: float = 0.7,
        recency_weight: float = 0.3,
        memory_type: MemoryType | None = None,
    ) -> list[dict[str, Any]]:
        """Return top-K memories scored by weighted semantic + recency mix.

        The recency component uses `1 / (1 + age_in_days)` so a brand-new
        row scores 1.0 and the score decays toward 0 as the row ages.
        """
        # Embedder boundary — failures arrive as EmbedderError already.
        query_vector = self._embedder.embed(query)

        # Build the candidate CTE; the optional memory_type filter gets
        # spliced into the WHERE clause without changing the parameter
        # order convention documented in the task spec.
        type_filter = "" if memory_type is None else " AND memory_type = %s"

        sql = (
            "WITH candidates AS ("
            "    SELECT id, user_id, content, memory_type, embedding,"
            "           embedding_model, created_at, last_accessed_at,"
            "           access_count, consolidated_into_id,"
            "           consolidated_from_ids, confidence,"
            "           (embedding <=> %s::vector) AS semantic_distance"
            "    FROM memories"
            f"    WHERE user_id = %s{type_filter}"
            "    ORDER BY embedding <=> %s::vector"
            f"    LIMIT {_HYBRID_CANDIDATE_POOL}"
            ") "
            "SELECT id, user_id, content, memory_type, embedding,"
            "       embedding_model, created_at, last_accessed_at,"
            "       access_count, consolidated_into_id,"
            "       consolidated_from_ids, confidence, semantic_distance,"
            "       (%s * (1.0 - semantic_distance)"
            "        + %s * (1.0 / (1.0 + EXTRACT(EPOCH FROM (NOW() - created_at)) / 86400.0))"
            "       ) AS score "
            "FROM candidates "
            "ORDER BY score DESC "
            "LIMIT %s"
        )

        if memory_type is None:
            params: tuple[Any, ...] = (
                query_vector,
                user_id,
                query_vector,
                semantic_weight,
                recency_weight,
                top_k,
            )
        else:
            params = (
                query_vector,
                user_id,
                memory_type.value,
                query_vector,
                semantic_weight,
                recency_weight,
                top_k,
            )

        try:
            with self._conn.cursor(row_factory=dict_row) as cur:
                cur.execute(sql, params)
                return list(cur.fetchall())
        except psycopg.Error as exc:
            raise MemorySQLError(f"hybrid retrieve failed: {exc}") from exc
