"""Domain types — dataclasses and enums for the public API.

Primitives only — no SDK-specific types. Per plan §1.5, every public
parameter and return value is expressible as a stdlib type so users on
any LLM SDK can construct and consume them without coupling.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from uuid import UUID


class MemoryType(str, Enum):
    """The three Tulving categories plus the reserved 'other' slot.

    Mirrors the SQL enum `memory_type` defined in migration 0001. The
    `'other'` value is reserved for user-defined extensions and is not
    written by any v1 code path (see iteration log iter 2 resolution #9).
    """

    SEMANTIC = "semantic"
    EPISODIC = "episodic"
    PROCEDURAL = "procedural"
    OTHER = "other"


class RetrievalMode(str, Enum):
    """Retrieval modes selectable on `retrieve(mode=...)`.

    Maps to the three retrieval services in `memorysql.core`:
        recency  -> RecencyRetriever
        semantic -> SemanticRetriever
        hybrid   -> HybridRetriever
    """

    RECENCY = "recency"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"


@dataclass(frozen=True, slots=True)
class Session:
    """A conversation session — mirrors the `sessions` table."""

    id: UUID
    user_id: UUID
    started_at: datetime
    ended_at: datetime | None
    summary: str | None


@dataclass(frozen=True, slots=True)
class Message:
    """A single chat turn — mirrors the `messages` table."""

    id: UUID
    session_id: UUID
    role: str
    content: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Memory:
    """A long-term memory — mirrors the `memories` table.

    Every column from the ER diagram is represented. `embedding` is a
    plain `list[float]` so this dataclass crosses the embedder/SDK
    boundary without importing pgvector or numpy types.
    """

    id: UUID
    user_id: UUID
    content: str
    memory_type: MemoryType
    embedding: list[float]
    embedding_model: str
    created_at: datetime
    last_accessed_at: datetime | None
    access_count: int
    consolidated_into_id: UUID | None
    consolidated_from_ids: list[UUID] | None
    confidence: int
    score: float | None = None
