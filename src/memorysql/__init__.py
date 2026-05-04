"""MemorySQL — a Postgres-based memory layer for AI agents.

Public API surface:

  - configure         (set DSN and embedder — call once before anything else)
  - add_message       (record a chat turn under a session)
  - add_memory        (write a long-term memory under a user)
  - retrieve          (recency / semantic / hybrid retrieval)
  - consolidate       (cluster near-duplicate episodics into one semantic)
  - touch             (mark a memory as useful — drives eviction filter)
  - end_session       (close a session — enables summarise / promote)
  - turn              (context manager: retrieve on enter, write on exit)

Types live in memorysql.types: MemoryType, RetrievalMode, Memory, Session, Message.
Workers live in memorysql.workers: consolidate, evict, summarize, dedupe_check, promote, extract_memories.

Per plan §1.5 (Pattern A), this package imports nothing from any LLM SDK.
The user owns their LLM call; MemorySQL exposes operations that wrap around it.
"""

from memorysql.api import (
    add_memory,
    add_message,
    configure,
    consolidate,
    end_session,
    retrieve,
    touch,
    turn,
)

__all__ = [
    "configure",
    "add_message",
    "add_memory",
    "retrieve",
    "consolidate",
    "touch",
    "end_session",
    "turn",
]

__version__ = "0.1.0"
