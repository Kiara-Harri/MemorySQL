"""v1.5 workers — exposed as plain callable functions, no scheduler.

Per iter 2 reversal in `docs/architecture/iteration-log.md`, these five
capabilities are plain functions. There is NO scheduling infrastructure
(cron, pg_cron, LISTEN/NOTIFY, message broker) inside MemorySQL — that
is named as a future improvement.

Scheduling is a deployment concern: a user who wants periodic
consolidation can wire a `make consolidate` target, a systemd timer, a
CI cron, an external scheduler — none of which we ship. Bundling a
transport into v1.5 was iter 1's mistake; iter 2 stripped it out.

Each function maps to exactly one responsibility:

    consolidate(user_id, *, llm_verify=None) — cluster episodics into one semantic
    evict()                                   — move stale rows to deleted_memories
    summarize(session_id, llm)                — write sessions.summary
    dedupe_check(content, user)               — synchronous pre-insert similarity check
    promote(session_id, llm)                  — session-end LLM extraction -> memories

Three of the five workers (`consolidate`, `summarize`, `promote`) take a
user-supplied LLM callable. MemorySQL never imports an LLM SDK directly
(plan §1.5 Pattern A); the caller owns the model client and passes the
function in.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from memorysql.exceptions import MemorySQLError
from memorysql.types import MemoryType


# Cosine-similarity threshold above which two episodic memories are
# considered near-duplicates and grouped into the same cluster. 0.7
# captures memories on the same topic phrased differently, not just
# near-identical sentences.
_CONSOLIDATION_SIMILARITY_THRESHOLD: float = 0.70

# Stale-row threshold for `evict()`. A memory is stale if it was never
# touched (`last_accessed_at IS NULL`) AND was created more than this
# many days ago. Mirrors the eviction-filter description in the schema
# migration.
_EVICTION_AGE_INTERVAL: str = "30 days"

# Cosine-distance threshold for `dedupe_check`. The pgvector `<=>`
# operator returns cosine distance (`1 - similarity`), so `< 0.1` means
# `similarity > 0.9` — a near-duplicate by any reasonable definition.
_DEDUPE_DISTANCE_THRESHOLD: float = 0.1


# ---------------------------------------------------------------------------
# Module-level state access
# ---------------------------------------------------------------------------
# Workers reuse the connection and embedder configured on the public API
# module via `memorysql.configure(...)`. Imported lazily inside `_state()`
# to avoid a circular import (`memorysql.api` imports types this module
# also uses, and the API module is constructed last).


def _state() -> tuple[Any, Any]:
    """Return the configured (connection, embedder) pair or raise.

    Raises `MemorySQLError` if the user has not yet called
    `memorysql.configure(...)` — workers cannot run without a bound
    connection and embedder.
    """
    from memorysql import api

    conn = api._conn
    embedder = api._embedder
    if conn is None or embedder is None:
        raise MemorySQLError("Call memorysql.configure() before using workers.")
    return conn, embedder


# ---------------------------------------------------------------------------
# Vector maths helpers
# ---------------------------------------------------------------------------
# Mistral's `mistral-embed` returns L2-normalised vectors, so the dot
# product equals cosine similarity. Computing in Python avoids a round
# trip to Postgres for every pair in the O(m²) clustering loop.


def _cosine_similarity(v1: list[float], v2: list[float]) -> float:
    """Return the dot product of two equal-length vectors.

    For L2-normalised vectors (Mistral's are), this equals cosine
    similarity. Caller must ensure both vectors have the same dimension.
    """
    return sum(a * b for a, b in zip(v1, v2, strict=True))


def _average_and_normalise(vectors: list[list[float]]) -> list[float]:
    """Element-wise mean of `vectors`, then L2-normalise.

    Used to derive a single embedding for a consolidated semantic memory
    from its source episodics. L2 normalisation keeps the resulting
    vector compatible with the cosine-distance HNSW index.
    """
    if not vectors:
        raise MemorySQLError("Cannot average an empty list of vectors.")

    dim = len(vectors[0])
    mean_vector = [
        sum(vector[index] for vector in vectors) / len(vectors)
        for index in range(dim)
    ]

    norm = math.sqrt(sum(component * component for component in mean_vector))
    if norm == 0.0:
        # Degenerate case: all-zero mean vector. Return as-is rather than
        # divide by zero; the caller will still get a valid 1024-dim list.
        return mean_vector
    return [component / norm for component in mean_vector]


# ---------------------------------------------------------------------------
# Clustering helper
# ---------------------------------------------------------------------------
# Connected-components clustering via union-find. Two memories sit in the
# same cluster if there is ANY chain of pairwise similarities above the
# threshold connecting them. This is the simplest correct grouping that
# does not arbitrarily split a chain of near-duplicates.


def _cluster_indices(
    embeddings: list[list[float]],
    threshold: float,
) -> list[list[int]]:
    """Group indices into connected components by pairwise similarity.

    Returns clusters of size >= 2 only — a singleton is not a cluster.
    O(m²) in the number of memories; bounded per-user, not global.
    """
    count = len(embeddings)
    parent = list(range(count))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]  # path compression
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        root_left = find(left)
        root_right = find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    for i in range(count):
        for j in range(i + 1, count):
            if _cosine_similarity(embeddings[i], embeddings[j]) > threshold:
                union(i, j)

    groups: dict[int, list[int]] = {}
    for index in range(count):
        root = find(index)
        groups.setdefault(root, []).append(index)

    return [members for members in groups.values() if len(members) >= 2]


# ---------------------------------------------------------------------------
# consolidate
# ---------------------------------------------------------------------------


def consolidate(
    user_id: UUID,
    *,
    llm_verify: Callable[[str], bool] | None = None,
) -> list[UUID]:
    """Cluster near-duplicate episodics for `user_id` and write semantic memories.

    Returns the ids of the new semantic memories created. Pairwise
    comparison is bounded by `user_id` (`O(m²)` per user, not `O(n²)`
    global). For clusters of size >= 3, an optional `llm_verify` callable
    confirms the cluster expresses one underlying claim before the
    consolidation write — clusters that fail verification are skipped.
    """
    conn, _ = _state()

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, content, embedding, embedding_model "
                "FROM memories "
                "WHERE user_id = %s AND memory_type = %s",
                (user_id, MemoryType.EPISODIC.value),
            )
            rows = cur.fetchall()
    except psycopg.Error as exc:
        raise MemorySQLError(f"consolidate fetch failed: {exc}") from exc

    if len(rows) < 2:
        return []

    memory_ids: list[UUID] = [row[0] for row in rows]
    contents: list[str] = [row[1] for row in rows]
    embeddings: list[list[float]] = [list(row[2]) for row in rows]
    embedding_models: list[str] = [row[3] for row in rows]

    clusters = _cluster_indices(embeddings, _CONSOLIDATION_SIMILARITY_THRESHOLD)

    new_semantic_ids: list[UUID] = []
    for cluster in clusters:
        cluster_contents = [contents[index] for index in cluster]
        combined_content = "\n".join(cluster_contents)

        # LLM verification gate — only invoked for clusters of size >= 3
        # AND only if the caller supplied a verifier. Skip on rejection.
        if len(cluster) >= 3 and llm_verify is not None:
            if not llm_verify(combined_content):
                continue

        cluster_embeddings = [embeddings[index] for index in cluster]
        averaged_embedding = _average_and_normalise(cluster_embeddings)

        source_ids = [memory_ids[index] for index in cluster]
        source_model = embedding_models[cluster[0]]
        confidence = len(cluster)

        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO memories ("
                    "    user_id, content, memory_type, embedding,"
                    "    embedding_model, confidence, consolidated_from_ids"
                    ") VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                    (
                        user_id,
                        combined_content,
                        MemoryType.SEMANTIC.value,
                        averaged_embedding,
                        source_model,
                        confidence,
                        source_ids,
                    ),
                )
                inserted = cur.fetchone()
                if inserted is None:
                    raise MemorySQLError("consolidate insert returned no row")
                new_semantic_id: UUID = inserted[0]

                cur.execute(
                    "UPDATE memories SET consolidated_into_id = %s "
                    "WHERE id = ANY(%s)",
                    (new_semantic_id, source_ids),
                )
            conn.commit()
        except psycopg.Error as exc:
            conn.rollback()
            raise MemorySQLError(f"consolidate write failed: {exc}") from exc

        new_semantic_ids.append(new_semantic_id)

    return new_semantic_ids


# ---------------------------------------------------------------------------
# evict
# ---------------------------------------------------------------------------


def evict() -> int:
    """Move stale memories (NULL `last_accessed_at`, older than 30 days) to deleted_memories.

    Returns the number of rows moved. One transaction per row:
    INSERT INTO deleted_memories ... ; DELETE FROM memories ... .
    `deletion_reason='eviction'`.
    """
    conn, _ = _state()

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM memories "
                "WHERE last_accessed_at IS NULL "
                f"  AND created_at < NOW() - INTERVAL '{_EVICTION_AGE_INTERVAL}'"
            )
            stale_ids = [row[0] for row in cur.fetchall()]
    except psycopg.Error as exc:
        raise MemorySQLError(f"evict scan failed: {exc}") from exc

    moved_count = 0
    for memory_id in stale_ids:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO deleted_memories ("
                    "    id, user_id, content, memory_type, embedding,"
                    "    embedding_model, created_at, last_accessed_at,"
                    "    access_count, consolidated_into_id,"
                    "    consolidated_from_ids, confidence,"
                    "    deleted_at, deletion_reason"
                    ") "
                    "SELECT id, user_id, content, memory_type, embedding,"
                    "       embedding_model, created_at, last_accessed_at,"
                    "       access_count, consolidated_into_id,"
                    "       consolidated_from_ids, confidence,"
                    "       NOW(), 'eviction' "
                    "FROM memories WHERE id = %s",
                    (memory_id,),
                )
                cur.execute("DELETE FROM memories WHERE id = %s", (memory_id,))
            conn.commit()
        except psycopg.Error as exc:
            conn.rollback()
            raise MemorySQLError(f"evict move failed: {exc}") from exc

        moved_count += 1

    return moved_count


# ---------------------------------------------------------------------------
# summarize
# ---------------------------------------------------------------------------


def summarize(session_id: UUID, llm: Callable[[str], str]) -> str:
    """Roll the session's messages into a summary; writes sessions.summary.

    Returns the summary string written. The user supplies the `llm`
    callable — MemorySQL never imports an LLM SDK directly. The callable
    receives the formatted conversation and must return a summary string.
    """
    conn, _ = _state()

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT role, content FROM messages "
                "WHERE session_id = %s ORDER BY created_at ASC",
                (session_id,),
            )
            rows = cur.fetchall()
    except psycopg.Error as exc:
        raise MemorySQLError(f"summarize fetch failed: {exc}") from exc

    formatted_messages = "\n".join(f"{role}: {content}" for role, content in rows)
    summary_text = llm(formatted_messages)

    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sessions SET summary = %s WHERE id = %s",
                (summary_text, session_id),
            )
        conn.commit()
    except psycopg.Error as exc:
        conn.rollback()
        raise MemorySQLError(f"summarize write failed: {exc}") from exc

    return summary_text


# ---------------------------------------------------------------------------
# dedupe_check
# ---------------------------------------------------------------------------


def dedupe_check(content: str, user_id: UUID) -> bool:
    """Return True if a near-duplicate of `content` already exists for `user_id`.

    Synchronous pre-insert similarity probe. Reuses the HNSW index — same
    query shape as semantic retrieval, with a cosine-distance threshold
    of 0.1 (similarity > 0.9). Used by the ingest path before insert; not
    a background worker.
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


# ---------------------------------------------------------------------------
# promote
# ---------------------------------------------------------------------------


def promote(session_id: UUID, llm: Callable[[str], str]) -> list[UUID]:
    """Extract facts from a session's messages and write them as memories.

    Returns the ids of the new memories created. The user supplies the
    `llm` callable — it receives the formatted conversation and must
    return a newline-separated list of facts. Each non-empty line is
    written as its own SEMANTIC memory under the session's user_id.
    Typically called immediately after `end_session(session_id)`.
    """
    conn, _ = _state()

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id FROM sessions WHERE id = %s",
                (session_id,),
            )
            session_row = cur.fetchone()
            if session_row is None:
                raise MemorySQLError(f"promote: session {session_id} not found")
            session_user_id: UUID = session_row[0]

            cur.execute(
                "SELECT role, content FROM messages "
                "WHERE session_id = %s ORDER BY created_at ASC",
                (session_id,),
            )
            message_rows = cur.fetchall()
    except psycopg.Error as exc:
        raise MemorySQLError(f"promote fetch failed: {exc}") from exc

    conversation = "\n".join(f"{role}: {content}" for role, content in message_rows)
    extraction = llm(conversation)

    facts = [line.strip() for line in extraction.split("\n") if line.strip()]
    if not facts:
        return []

    # Imported here (not at module scope) to mirror the lazy import used
    # in `_state()` and avoid circulars: `memorysql.api` imports from
    # `memorysql.types` and may in future import from this module.
    from memorysql import api

    new_memory_ids: list[UUID] = []
    for fact in facts:
        new_memory_ids.append(
            api.add_memory(session_user_id, fact, MemoryType.SEMANTIC)
        )

    return new_memory_ids
