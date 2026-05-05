"""dedupe — synchronous pre-insert similarity check against existing memories."""

from __future__ import annotations

from uuid import UUID

import psycopg

from memory.exceptions import MemorySQLError
from memory.workers._shared import _state

# Cosine-distance threshold (`<=>` returns distance, not similarity).
# `< 0.1` means `similarity > 0.9` — a near-duplicate by any reasonable definition.
_DEDUPE_DISTANCE_THRESHOLD: float = 0.1


def dedupe_check(content: str, user_id: UUID) -> bool:
    """Return True if a near-duplicate of `content` already exists for `user_id`.

    Reuses the HNSW index — same query shape as semantic retrieval. Used
    by the ingest path before insert; not a background worker.
    """
    conn, embedder = _state()

    query_vector = embedder.embed(content)

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM memories "
                "WHERE user_id = %s AND (embedding <=> %s::vector) < %s "
                "LIMIT 1",
                (user_id, query_vector, _DEDUPE_DISTANCE_THRESHOLD),
            )
            hit = cur.fetchone()
    except psycopg.Error as exc:
        raise MemorySQLError(f"dedupe_check failed: {exc}") from exc

    return hit is not None
