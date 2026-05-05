"""HybridRetriever — recency-weighted semantic search via HNSW over-fetch + SQL CTE re-rank.

Implements the pattern from plan §7: inner CTE pulls 50 candidates by
pure semantic distance using the HNSW index (`O(log n)`); outer query
re-ranks the 50 with the weighted score `semantic_weight * distance +
recency_weight * normalised_age` and applies the final `LIMIT k`. The
naive single `ORDER BY weighted-score` approach is rejected because it
cannot use the HNSW index. Weights are tunable per call.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from memory.embedding import Embedder
from memory.exceptions import MemorySQLError
from memory.types import MemoryType

# Inner CTE over-fetch size. Pulled by HNSW in `O(log n)`; the outer
# re-rank then applies the weighted score and the user's `top_k`.
_HYBRID_CANDIDATE_POOL: int = 50


class HybridRetriever:
    """Recency-weighted semantic search via HNSW over-fetch + SQL CTE re-rank."""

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
        query_vector = self._embedder.embed(query)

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
