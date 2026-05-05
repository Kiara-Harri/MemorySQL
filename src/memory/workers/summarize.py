"""summarize — roll a session's messages into a summary stored on sessions.summary."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import psycopg

from memory.exceptions import MemorySQLError
from memory.workers._shared import _state


def summarize(session_id: UUID, llm: Callable[[str], str]) -> str:
    """Roll the session's messages into a summary; writes sessions.summary.

    Returns the summary string written. The caller supplies the `llm`
    callable — this library never imports an LLM SDK directly.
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
