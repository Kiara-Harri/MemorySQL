"""Public API surface — the six operations + `turn()` context manager.

Per plan §1.5 (Pattern A), every signature here takes only primitives
(str, dict, UUID, list[float], enum) so the caller can wire MemorySQL
around any LLM SDK without a translation layer.

Phase 4 wires bodies to the core services and workers. Module-level
state (`_conn`, `_embedder`) is set by `configure(dsn=..., embedder=...)`
and consumed by every operation. This is the simplest possible state
model for a single-process library; multi-tenant deployments can move
to a per-call connection factory in v2 without changing signatures.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg

from memorysql.core import HybridRetriever, IngestService, SemanticRetriever
from memorysql.db import get_connection
from memorysql.embedder import Embedder
from memorysql.exceptions import MemorySQLError
from memorysql.types import Memory, MemoryType, RetrievalMode

# Default hybrid weights — exposed as `retrieve()` parameters per iter 2
# resolution (architecture-iteration log iter 2 change #4). Recorded as
# module constants so callers can introspect / override consistently.
DEFAULT_SEMANTIC_WEIGHT: float = 0.7
DEFAULT_RECENCY_WEIGHT: float = 0.3


# ---------------------------------------------------------------------------
# Module-level state — set by `configure(...)`, consumed by every operation.
# ---------------------------------------------------------------------------

_conn: psycopg.Connection | None = None  # type: ignore[type-arg]
_embedder: Embedder | None = None


def _require_configured() -> tuple[psycopg.Connection, Embedder]:  # type: ignore[type-arg]
    """Return (connection, embedder) or raise if `configure()` was not called."""
    if _conn is None or _embedder is None:
        raise MemorySQLError("Call memorysql.configure(dsn=..., embedder=...) first.")
    return _conn, _embedder


def configure(dsn: str, embedder: Embedder) -> None:
    """Open a connection and set the embedder for all API operations."""
    global _conn, _embedder
    _conn = get_connection(dsn)
    _embedder = embedder


# ---------------------------------------------------------------------------
# Six core operations.
# ---------------------------------------------------------------------------


def add_message(
    session_id: UUID,
    role: str,
    content: str,
) -> UUID:
    """Append a chat turn to a session; returns the new message id."""
    conn, embedder = _require_configured()
    return IngestService(conn, embedder).insert_message(session_id, role, content)


def add_memory(
    user_id: UUID,
    content: str,
    memory_type: MemoryType,
    *,
    confidence: int = 1,
    consolidated_from_ids: list[UUID] | None = None,
) -> UUID:
    """Insert a long-term memory under `user_id`; returns the new memory id."""
    conn, embedder = _require_configured()
    return IngestService(conn, embedder).insert_memory(
        user_id,
        content,
        memory_type,
        confidence=confidence,
        consolidated_from_ids=consolidated_from_ids,
    )


def retrieve(
    query: str,
    user_id: UUID,
    *,
    mode: RetrievalMode = RetrievalMode.HYBRID,
    top_k: int = 5,
    memory_type: MemoryType | None = None,
    semantic_weight: float = DEFAULT_SEMANTIC_WEIGHT,
    recency_weight: float = DEFAULT_RECENCY_WEIGHT,
) -> list[Memory]:
    """Retrieve top-K memories for `query` under `mode`; returns typed Memory rows."""
    conn, embedder = _require_configured()

    if mode == RetrievalMode.RECENCY:
        rows = _retrieve_recency(conn, user_id, top_k, memory_type)
    elif mode == RetrievalMode.SEMANTIC:
        rows = SemanticRetriever(conn, embedder).retrieve(
            query, user_id, top_k, memory_type
        )
    else:  # HYBRID
        rows = HybridRetriever(conn, embedder).retrieve(
            query,
            user_id,
            top_k,
            semantic_weight=semantic_weight,
            recency_weight=recency_weight,
            memory_type=memory_type,
        )

    return [_row_to_memory(row) for row in rows]


def consolidate(user_id: UUID) -> list[UUID]:
    """Cluster near-duplicate episodics into semantic memories; returns new ids."""
    # Imported here (not at module level) to avoid the circular import:
    # workers may want to call back into the public API for retrieval.
    from memorysql import workers

    return workers.consolidate(user_id)


def touch(memory_id: UUID) -> None:
    """Set `last_accessed_at = NOW()` and increment `access_count` for the given id."""
    conn, _ = _require_configured()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE memories "
                "SET last_accessed_at = NOW(), access_count = access_count + 1 "
                "WHERE id = %s",
                (memory_id,),
            )
        conn.commit()
    except psycopg.Error as exc:
        conn.rollback()
        raise MemorySQLError(f"touch failed: {exc}") from exc


def end_session(session_id: UUID) -> None:
    """Set `sessions.ended_at = NOW()`; enables summarise / promote to fire."""
    conn, _ = _require_configured()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sessions SET ended_at = NOW() WHERE id = %s",
                (session_id,),
            )
        conn.commit()
    except psycopg.Error as exc:
        conn.rollback()
        raise MemorySQLError(f"end_session failed: {exc}") from exc


# ---------------------------------------------------------------------------
# Private helpers.
# ---------------------------------------------------------------------------
# `RECENCY` mode on `retrieve()` queries the `memories` table directly —
# distinct from `core.RecencyRetriever`, which serves last-N messages from
# a session. Keeping this query here (not in core) avoids inventing a new
# service class for a single SQL statement.


def _retrieve_recency(
    conn: psycopg.Connection,  # type: ignore[type-arg]
    user_id: UUID,
    top_k: int,
    memory_type: MemoryType | None,
) -> list[dict[str, Any]]:
    """Return the most recent memories for `user_id` ordered by `created_at` DESC."""
    base_sql = (
        "SELECT id, user_id, content, memory_type, embedding, embedding_model, "
        "created_at, last_accessed_at, access_count, consolidated_into_id, "
        "consolidated_from_ids, confidence "
        "FROM memories "
        "WHERE user_id = %s"
    )
    params: list[Any] = [user_id]

    if memory_type is not None:
        base_sql += " AND memory_type = %s"
        params.append(memory_type.value)

    base_sql += " ORDER BY created_at DESC LIMIT %s"
    params.append(top_k)

    with conn.cursor() as cur:
        cur.execute(base_sql, tuple(params))
        columns = [desc[0] for desc in cur.description]
        return [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]


def _row_to_memory(row: dict[str, Any]) -> Memory:
    """Build a `Memory` dataclass from a dict row (column name -> value)."""
    return Memory(
        id=row["id"],
        user_id=row["user_id"],
        content=row["content"],
        memory_type=MemoryType(row["memory_type"]),
        embedding=row["embedding"],
        embedding_model=row["embedding_model"],
        created_at=row["created_at"],
        last_accessed_at=row["last_accessed_at"],
        access_count=row["access_count"],
        consolidated_into_id=row["consolidated_into_id"],
        consolidated_from_ids=row["consolidated_from_ids"],
        confidence=row["confidence"],
        score=row.get("score"),
    )


# ---------------------------------------------------------------------------
# `memory.turn(...)` context manager — convenience wrapper.
# ---------------------------------------------------------------------------
# Composes `retrieve` (on enter) and `add_message` (on exit). The user calls
# their LLM SDK inside the `with` block and records the assistant response
# via `turn.record_assistant_response(text)`. No SDK coupling.


class _Turn:
    """Yielded inside `with memory.turn(...) as turn:`.

    Exposes `turn.context` (retrieved memories for prompt injection) and
    `turn.record_assistant_response(text)` (writes the assistant message
    on `__exit__`).
    """

    context: list[Memory]
    _pending_response: str | None

    def record_assistant_response(self, content: str) -> None:
        """Stage the assistant turn to be written on context exit."""
        self._pending_response = content


@contextmanager
def turn(
    session_id: UUID,
    user_id: UUID,
    user_message: str,
    *,
    top_k: int = 5,
    mode: RetrievalMode = RetrievalMode.HYBRID,
) -> Iterator[_Turn]:
    """Context manager: retrieve on enter, write user + assistant turns on exit."""
    _require_configured()

    add_message(session_id, "user", user_message)
    context = retrieve(user_message, user_id, top_k=top_k, mode=mode)

    active_turn = _Turn()
    active_turn.context = context
    active_turn._pending_response = None

    yield active_turn

    if active_turn._pending_response is not None:
        add_message(session_id, "assistant", active_turn._pending_response)
