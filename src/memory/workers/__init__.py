"""Workers — background processing jobs for memory management.

Each worker is a plain function. There is no scheduling infrastructure
inside this library — that is a deployment concern.

    consolidate(user_id, *, llm_verify=None) — cluster episodics into one semantic
    evict()                                   — move stale rows to deleted_memories
    summarize(session_id, llm)                — write sessions.summary
    dedupe_check(content, user_id)            — synchronous pre-insert similarity check
    extract_memories(session_id, llm)         — end-of-session LLM extraction -> memories
    classify_memory(content, llm)             — classify text into SEMANTIC/EPISODIC/PROCEDURAL
    promote(session_id, llm)                  — session-end fact extraction -> memories

Three workers (`consolidate`, `summarize`, `promote`, `extract_memories`) take a
user-supplied LLM callable. This library never imports an LLM SDK directly
(Pattern A); the caller owns the model client and passes the function in.
"""

from memory.workers.classify import classify_memory
from memory.workers.consolidate import consolidate
from memory.workers.dedupe import dedupe_check
from memory.workers.evict import evict
from memory.workers.extract import extract_memories
from memory.workers.promote import promote
from memory.workers.summarize import summarize

__all__ = [
    "consolidate",
    "evict",
    "summarize",
    "dedupe_check",
    "extract_memories",
    "classify_memory",
    "promote",
]
