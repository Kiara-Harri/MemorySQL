"""Core services — ingest + the three retrieval services.

Maps 1:1 onto the "Core services" subgraph in
`docs/architecture/component-diagram.md` Diagram 1:

    IngestService     — writes sessions / messages / memories;
                        stamps `embedding_model` on every memory row
    RecencyRetriever  — composite B-tree on (session_id, created_at DESC)
    SemanticRetriever — HNSW over memories.embedding (cosine distance)
    HybridRetriever   — HNSW over-fetch (LIMIT 50) + SQL CTE re-rank
                        (per plan §7); weights tunable via retrieve()

Bodies are stubs in Phase 2; queries land in Phase 4.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from memorysql.embedder import Embedder
from memorysql.types import MemoryType


class IngestService:
    """Single entry point for every write to sessions / messages / memories.

    Stamps `memories.embedding_model` from the embedder's `name` attribute
    on every insert (iter 2 addition).
    """

    def __init__(self, connection: Any, embedder: Embedder) -> None:
        """Bind to a psycopg connection and a configured embedder."""
        raise NotImplementedError("Phase 4 build")

    def insert_session(self, user_id: UUID) -> UUID:
        """Create a new session row; returns its id."""
        raise NotImplementedError("Phase 4 build")

    def insert_message(self, session_id: UUID, role: str, content: str) -> UUID:
        """Append a message under a session; returns its id."""
        raise NotImplementedError("Phase 4 build")

    def insert_memory(
        self,
        user_id: UUID,
        content: str,
        memory_type: MemoryType,
        *,
        confidence: int = 1,
        consolidated_from_ids: list[UUID] | None = None,
    ) -> UUID:
        """Embed, then insert a memory; returns its id."""
        raise NotImplementedError("Phase 4 build")


class RecencyRetriever:
    """Last-N messages from a session, served by composite B-tree index."""

    def __init__(self, connection: Any) -> None:
        """Bind to a psycopg connection."""
        raise NotImplementedError("Phase 4 build")

    def retrieve(self, session_id: UUID, top_k: int) -> list[dict[str, Any]]:
        """Return the last `top_k` messages from `session_id`, newest first."""
        raise NotImplementedError("Phase 4 build")


class SemanticRetriever:
    """Top-K memories by cosine distance over the HNSW index."""

    def __init__(self, connection: Any, embedder: Embedder) -> None:
        """Bind to a psycopg connection and the embedder used at write time."""
        raise NotImplementedError("Phase 4 build")

    def retrieve(
        self,
        query: str,
        user_id: UUID,
        top_k: int,
        memory_type: MemoryType | None = None,
    ) -> list[dict[str, Any]]:
        """Return top-K memories for `query` ranked by cosine similarity."""
        raise NotImplementedError("Phase 4 build")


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
        raise NotImplementedError("Phase 4 build")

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
        """Return top-K memories scored by weighted semantic + recency mix."""
        raise NotImplementedError("Phase 4 build")
