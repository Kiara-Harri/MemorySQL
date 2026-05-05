"""promote — extract facts from a session and write them as SEMANTIC memories."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import psycopg

from memory.exceptions import MemorySQLError
from memory.types import MemoryType
from memory.workers._shared import _state


def promote(session_id: UUID, llm: Callable[[str], str]) -> list[UUID]:
    """Extract facts from a session's messages and write them as memories.

    Returns the ids of the new memories created. The caller supplies the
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

    from memory import api

    new_memory_ids: list[UUID] = []
    for fact in facts:
        new_memory_ids.append(
            api.add_memory(session_user_id, fact, MemoryType.SEMANTIC)
        )

    return new_memory_ids
