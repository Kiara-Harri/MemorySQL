"""evict — move stale memories to deleted_memories."""

from __future__ import annotations

import psycopg

from memory.exceptions import MemorySQLError
from memory.workers._shared import _state

_EVICTION_AGE_INTERVAL: str = "30 days"


def evict() -> int:
    """Move stale memories (NULL `last_accessed_at`, older than 30 days) to deleted_memories.

    Returns the number of rows moved. `deletion_reason='eviction'`.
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
