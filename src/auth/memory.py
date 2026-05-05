"""ScopedMemory — context-binding wrapper around the memory public API.

A `ScopedMemory` instance binds a verified `User` to every memory call.
The constructor takes the user once; thereafter, no method exposes a
`user_id` parameter, which means the caller cannot override it. This
is the bridge that makes the three-layer defence chain explicit:

    Layer 1 (auth)  -->  verified User  -->  ScopedMemory(user)  -->  memory
                                            (user.id bound here)
"""

from __future__ import annotations

from uuid import UUID

import memory
from auth.exceptions import MemoryAuthError
from auth.types import User
from memory.types import Memory, MemoryType, RetrievalMode


def _verify_owns_session(user_id: UUID, session_id: UUID) -> None:
    conn, _ = memory.api._require_configured()
    with conn.cursor() as cur:
        cur.execute("SELECT user_id FROM sessions WHERE id = %s", (session_id,))
        row = cur.fetchone()
    if row is None or row[0] != user_id:
        raise MemoryAuthError(f"Session {session_id} not owned by user {user_id}")


def _verify_owns_memory(user_id: UUID, memory_id: UUID) -> None:
    conn, _ = memory.api._require_configured()
    with conn.cursor() as cur:
        cur.execute("SELECT user_id FROM memories WHERE id = %s", (memory_id,))
        row = cur.fetchone()
    if row is None or row[0] != user_id:
        raise MemoryAuthError(f"Memory {memory_id} not owned by user {user_id}")


class ScopedMemory:
    """Memory operations pre-scoped to one verified user.

    Every method delegates to `memory` with the bound user id; the
    caller cannot supply a different user.
    """

    def __init__(self, user: User) -> None:
        """Bind a verified User; subsequent calls scope to user.id."""
        self._user = user

    def retrieve(
        self,
        query: str,
        *,
        mode: RetrievalMode = RetrievalMode.HYBRID,
        top_k: int = 5,
    ) -> list[Memory]:
        """Retrieve top-K memories for the bound user under the given mode."""
        return memory.retrieve(
            query,
            user_id=self._user.id,
            mode=mode,
            top_k=top_k,
        )

    def add_memory(
        self,
        content: str,
        memory_type: MemoryType,
        *,
        confidence: int = 1,
    ) -> UUID:
        """Insert a long-term memory under the bound user; return the new id."""
        return memory.add_memory(
            user_id=self._user.id,
            content=content,
            memory_type=memory_type,
            confidence=confidence,
        )

    def add_message(self, session_id: UUID, role: str, content: str) -> UUID:
        """Append a chat turn to a session belonging to the bound user."""
        _verify_owns_session(self._user.id, session_id)
        return memory.add_message(session_id, role, content)

    def touch(self, memory_id: UUID) -> None:
        """Mark a memory as accessed; updates last_accessed_at + access_count."""
        _verify_owns_memory(self._user.id, memory_id)
        memory.touch(memory_id)

    def end_session(self, session_id: UUID) -> None:
        """Mark a session as ended; sets sessions.ended_at = NOW()."""
        _verify_owns_session(self._user.id, session_id)
        memory.end_session(session_id)
