"""Public API surface — the six operations + `turn()` context manager.

Per plan §1.5 (Pattern A), every signature here takes only primitives
(str, dict, UUID, list[float], enum) so the caller can wire MemorySQL
around any LLM SDK without a translation layer.

Bodies are stubs (`raise NotImplementedError`) — implementation lands
in Phase 4. Type hints and one-line docstrings are the contract for
Phase 2.5 review and Phase 3 signature locking.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from memorysql.types import Memory, MemoryType, RetrievalMode

# Default hybrid weights — exposed as `retrieve()` parameters per iter 2
# resolution (architecture-iteration log iter 2 change #4). Recorded as
# module constants so callers can introspect / override consistently.
DEFAULT_SEMANTIC_WEIGHT: float = 0.7
DEFAULT_RECENCY_WEIGHT: float = 0.3


def add_message(
    session_id: UUID,
    role: str,
    content: str,
) -> UUID:
    """Append a chat turn to a session; returns the new message id."""
    raise NotImplementedError("Phase 4 build")


def add_memory(
    user_id: UUID,
    content: str,
    memory_type: MemoryType,
    *,
    confidence: int = 1,
    consolidated_from_ids: list[UUID] | None = None,
) -> UUID:
    """Insert a long-term memory under `user_id`; returns the new memory id."""
    raise NotImplementedError("Phase 4 build")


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
    raise NotImplementedError("Phase 4 build")


def consolidate(user_id: UUID) -> list[UUID]:
    """Cluster near-duplicate episodics into semantic memories; returns new ids."""
    raise NotImplementedError("Phase 4 build")


def touch(memory_id: UUID) -> None:
    """Set `last_accessed_at = NOW()` and increment `access_count` for the given id."""
    raise NotImplementedError("Phase 4 build")


def end_session(session_id: UUID) -> None:
    """Set `sessions.ended_at = NOW()`; enables summarise / promote to fire."""
    raise NotImplementedError("Phase 4 build")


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

    def record_assistant_response(self, content: str) -> None:
        """Stage the assistant turn to be written on context exit."""
        raise NotImplementedError("Phase 4 build")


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
    raise NotImplementedError("Phase 4 build")
    yield  # pragma: no cover — structural placeholder; Phase 4 yields _Turn(...)
