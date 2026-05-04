"""Demo 2 — Episodic consolidation into semantic memories.

Shows how workers.consolidate() detects near-duplicate episodic memories
and merges them into a single semantic memory:
  1. Configure MemorySQL (DB + Mistral embedder)
  2. Create a user identity
  3. Write 5 episodic memories that are clearly near-duplicates of each other
     (all about the same topic: Python async/await)
  4. Print the "before" state — all episodics with their content
  5. Run workers.consolidate(user_id) — the clustering and merge step
  6. Print the "after" state — new semantic memories created, source
     episodics now have consolidated_into_id set
  7. Print a side-by-side summary: Before N episodics → After M semantics

Consolidation uses cosine similarity (threshold 0.85) on the stored
embeddings to detect clusters. Five near-identical sentences about
Python async are virtually guaranteed to cluster together with real
Mistral embeddings.

No LLM is invoked — workers.consolidate() runs purely in Python + Postgres.

Required environment variables:
  MEMORYSQL_TEST_DSN   — psycopg-compatible DSN, e.g.
                         postgresql://user:pass@localhost:5432/memorysql
  Embedding_Model_API      — Mistral AI API key (used only for embeddings)
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from uuid import UUID, uuid4


def _load_dotenv() -> None:
    env_file = Path(__file__).parent.parent / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value

_load_dotenv()

import memorysql
from memorysql import workers
from memorysql.core import IngestService
from memorysql.embedder import MistralEmbedder
from memorysql.types import Memory, MemoryType, RetrievalMode


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        print(f"Error: environment variable {name!r} is not set.")
        print("Set it before running this demo, e.g.:")
        print(f"  export {name}=<value>")
        sys.exit(1)
    return value


def _fetch_episodics(user_id: UUID) -> list[Memory]:
    """Retrieve all episodic memories for user_id ordered by creation time."""
    return memorysql.retrieve(
        query="",
        user_id=user_id,
        mode=RetrievalMode.RECENCY,
        top_k=50,
        memory_type=MemoryType.EPISODIC,
    )


def _fetch_semantics(user_id: UUID) -> list[Memory]:
    """Retrieve all semantic memories for user_id ordered by creation time."""
    return memorysql.retrieve(
        query="",
        user_id=user_id,
        mode=RetrievalMode.RECENCY,
        top_k=50,
        memory_type=MemoryType.SEMANTIC,
    )


def _print_episodic(mem: Memory, *, indent: str = "  ") -> None:
    consolidated = (
        f"-> consolidated_into={mem.consolidated_into_id}"
        if mem.consolidated_into_id
        else "(not yet consolidated)"
    )
    print(f"{indent}[episodic] {mem.content!r}")
    print(f"{indent}           id={mem.id}  {consolidated}")


def _print_semantic(mem: Memory, *, indent: str = "  ") -> None:
    source_count = (
        len(mem.consolidated_from_ids) if mem.consolidated_from_ids else 0
    )
    print(f"{indent}[semantic] confidence={mem.confidence}  "
          f"consolidated_from={source_count} episodics")
    lines = mem.content.splitlines()
    for line in lines:
        print(f"{indent}           > {line}")
    print(f"{indent}           id={mem.id}")


def main() -> None:
    dsn = _require_env("MEMORYSQL_TEST_DSN")
    mistral_key = _require_env("Embedding_Model_API")

    # ------------------------------------------------------------------
    # 1. Configure
    # ------------------------------------------------------------------
    print("\n=== [1] Configure MemorySQL ===")
    embedder = MistralEmbedder(api_key=mistral_key)
    memorysql.configure(dsn=dsn, embedder=embedder)
    print("Connected to DB and embedder ready.")

    # ------------------------------------------------------------------
    # 2. Create a user
    # ------------------------------------------------------------------
    print("\n=== [2] Create user ===")
    user_id: UUID = uuid4()
    print(f"User ID: {user_id}")

    # ------------------------------------------------------------------
    # 3. Write near-duplicate episodic memories
    # ------------------------------------------------------------------
    print("\n=== [3] Write near-duplicate episodic memories ===")

    near_duplicate_episodics: list[str] = [
        "User asked about Python async today.",
        "User asked how asyncio works.",
        "User wants to understand async/await in Python.",
        "User is learning asynchronous Python programming.",
        "User had questions about Python's asyncio event loop.",
    ]

    episodic_ids: list[UUID] = []
    for content in near_duplicate_episodics:
        mid = memorysql.add_memory(user_id, content, MemoryType.EPISODIC)
        episodic_ids.append(mid)
        print(f"  Stored: {content!r}")

    print(f"\n  Total episodics written: {len(episodic_ids)}")

    # ------------------------------------------------------------------
    # 4. Before state
    # ------------------------------------------------------------------
    print("\n=== [4] BEFORE consolidation ===")
    before_episodics = _fetch_episodics(user_id)
    before_semantics = _fetch_semantics(user_id)

    print(f"  Episodics: {len(before_episodics)}")
    for mem in before_episodics:
        _print_episodic(mem)

    print(f"\n  Semantics: {len(before_semantics)}")
    if not before_semantics:
        print("  (none)")

    # ------------------------------------------------------------------
    # 5. Run consolidation
    # ------------------------------------------------------------------
    print("\n=== [5] Run workers.consolidate(user_id) ===")
    print("  Clustering episodics by cosine similarity (threshold 0.85)...")
    new_semantic_ids: list[UUID] = workers.consolidate(user_id)
    print(f"  Consolidation complete. New semantic memory IDs created: {len(new_semantic_ids)}")
    for sid in new_semantic_ids:
        print(f"    {sid}")

    # ------------------------------------------------------------------
    # 6. After state
    # ------------------------------------------------------------------
    print("\n=== [6] AFTER consolidation ===")
    after_episodics = _fetch_episodics(user_id)
    after_semantics = _fetch_semantics(user_id)

    print(f"  Episodics: {len(after_episodics)} (same rows, now with consolidated_into_id set)")
    for mem in after_episodics:
        _print_episodic(mem)

    print(f"\n  Semantics: {len(after_semantics)}")
    for mem in after_semantics:
        _print_semantic(mem)

    # ------------------------------------------------------------------
    # 7. Side-by-side summary
    # ------------------------------------------------------------------
    print("\n=== [7] Summary ===")
    consolidated_count = sum(
        1 for m in after_episodics if m.consolidated_into_id is not None
    )
    print(
        f"  Before: {len(before_episodics)} episodic(s), "
        f"{len(before_semantics)} semantic(s)"
    )
    print(
        f"  After : {len(after_episodics)} episodic(s) "
        f"({consolidated_count} now marked consolidated_into_id), "
        f"{len(after_semantics)} semantic(s)"
    )
    print(
        f"\n  Result: {len(before_episodics)} episodics "
        f"-> {len(new_semantic_ids)} new semantic memory(ies)"
    )

    print("\n=== Demo complete ===\n")


if __name__ == "__main__":
    main()
