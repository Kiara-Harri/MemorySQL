"""ScopedMemory — context-binding wrapper around the memorysql public API.

A `ScopedMemory` instance binds a verified `User` to every memory call.
The constructor takes the user once; thereafter, no method exposes a
`user_id` parameter, which means the caller cannot override it. This
is the bridge that makes the three-layer defence chain explicit:

    Layer 1 (auth)  -->  verified User  -->  ScopedMemory(user)  -->  memorysql
                                            (user.id bound here)

Phase 4 wires every method to its corresponding `memorysql` function
with `user_id=self._user.id` pre-filled. The `memorysql` import below
is the seam those calls flow through.
"""

from __future__ import annotations

from uuid import UUID

import memorysql
from memorysql.types import Memory, MemoryType, RetrievalMode

from memoryauth.types import User


class ScopedMemory:
    """Memory operations pre-scoped to one verified user.

    Every method delegates to `memorysql` with the bound user id; the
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
        raise NotImplementedError

    def add_memory(
        self,
        content: str,
        memory_type: MemoryType,
        *,
        confidence: int = 1,
    ) -> UUID:
        """Insert a long-term memory under the bound user; return the new id."""
        raise NotImplementedError

    def add_message(self, session_id: UUID, role: str, content: str) -> UUID:
        """Append a chat turn to a session belonging to the bound user.

        # TODO Phase 4: verify session_id belongs to self._user.id before
        # delegating. Query: SELECT user_id FROM sessions WHERE id = session_id.
        # If absent or user_id != self._user.id raise MemoryAuthError (R19).
        """
        raise NotImplementedError

    def touch(self, memory_id: UUID) -> None:
        """Mark a memory as accessed; updates last_accessed_at + access_count.

        # TODO Phase 4: verify memory_id belongs to self._user.id before
        # delegating. Query: SELECT user_id FROM memories WHERE id = memory_id.
        # If absent or user_id != self._user.id raise MemoryAuthError (R20).
        """
        raise NotImplementedError

    def end_session(self, session_id: UUID) -> None:
        """Mark a session as ended; sets sessions.ended_at = NOW().

        # TODO Phase 4: verify session_id belongs to self._user.id before
        # delegating. Query: SELECT user_id FROM sessions WHERE id = session_id.
        # If absent or user_id != self._user.id raise MemoryAuthError (R20).
        """
        raise NotImplementedError


# Re-export the wrapped memorysql module for type-checker visibility — keeps
# `import memoryauth.memory as m; m.memorysql` valid in Phase 4 wiring.
__all__ = ["ScopedMemory", "memorysql"]
