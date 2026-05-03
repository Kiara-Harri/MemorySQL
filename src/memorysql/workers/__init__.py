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

    consolidate(user_id)         — cluster episodics into one semantic
    evict()                       — move stale rows to deleted_memories
    summarize(session_id)         — write sessions.summary
    dedupe_check(content, user)   — synchronous pre-insert similarity check
    promote(session_id)           — session-end LLM extraction -> memories
"""

from __future__ import annotations

from uuid import UUID


def consolidate(user_id: UUID) -> list[UUID]:
    """Cluster near-duplicate episodics for `user_id` and write semantic memories.

    Returns the ids of the new semantic memories created. Pairwise
    comparison is bounded by `user_id` (`O(m²)` per user, not `O(n²)`
    global). For clusters of size >= 3, an LLM verification call (the
    user supplies the callable) confirms the cluster expresses one
    underlying claim before the consolidation write.
    """
    raise NotImplementedError("Phase 4 build")


def evict() -> int:
    """Move stale memories (NULL `last_accessed_at`, older than threshold) to deleted_memories.

    Returns the number of rows moved. Single transaction per memory:
    INSERT INTO deleted_memories ... ; DELETE FROM memories ... .
    `deletion_reason='eviction'`.
    """
    raise NotImplementedError("Phase 4 build")


def summarize(session_id: UUID) -> str:
    """Roll the session's messages into a summary; writes sessions.summary.

    Returns the summary string written. Requires a user-supplied LLM
    callable (no LLM SDK coupling inside MemorySQL).
    """
    raise NotImplementedError("Phase 4 build")


def dedupe_check(content: str, user_id: UUID) -> bool:
    """Return True if a near-duplicate of `content` already exists for `user_id`.

    Synchronous pre-insert similarity probe. Reuses the HNSW index — same
    query as semantic retrieval, with a similarity threshold check. Used
    by the ingest path before insert; not a background worker.
    """
    raise NotImplementedError("Phase 4 build")


def promote(session_id: UUID) -> list[UUID]:
    """Extract facts from a session's messages and write them as memories.

    Returns the ids of the new memories created. Requires a user-supplied
    LLM callable for the extraction step. Typically called immediately
    after `end_session(session_id)`.
    """
    raise NotImplementedError("Phase 4 build")
