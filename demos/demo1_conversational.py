"""Demo 1 — Conversational memory read/write cycle.

Shows the core MemorySQL memory loop in a multi-turn conversation:
  1. Configure MemorySQL (DB + Mistral embedder)
  2. Create a user identity and a session
  3. Write explicit long-term memories about the user
  4. Simulate a 3-turn conversation via add_message()
  5. Retrieve memories relevant to a query
  6. Touch the top-ranked memory (register access)
  7. End the session cleanly

No LLM API is called. All "assistant" responses are hardcoded strings.
The demo exercises the full memory read/write surface without requiring
anything beyond a running Postgres + pgvector DB and a Mistral API key
for embeddings.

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


def _print_memory(index: int, mem: Memory) -> None:
    print(f"  [{index + 1}] type={mem.memory_type.value:<10}  "
          f"access_count={mem.access_count}  "
          f"content={mem.content!r}")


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
    # 2. Create a user and a session
    # ------------------------------------------------------------------
    print("\n=== [2] Create user and session ===")
    from memorysql import api

    user_id: UUID = uuid4()
    print(f"User ID: {user_id}")

    session_id: UUID = IngestService(api._conn, api._embedder).insert_session(user_id)
    print(f"Session ID: {session_id}")

    # ------------------------------------------------------------------
    # 3. Write explicit long-term memories about the user
    # ------------------------------------------------------------------
    print("\n=== [3] Write long-term memories ===")

    memories_to_add: list[tuple[str, MemoryType]] = [
        ("User's name is Priya Mehta.", MemoryType.SEMANTIC),
        ("Priya prefers concise, bullet-point answers over long prose.", MemoryType.SEMANTIC),
        (
            "Priya mentioned she attended PyCon US 2024 and gave a talk on "
            "async patterns in FastAPI.",
            MemoryType.EPISODIC,
        ),
        (
            "Priya's primary programming language is Python; she also uses "
            "TypeScript for frontend work.",
            MemoryType.SEMANTIC,
        ),
    ]

    memory_ids: list[UUID] = []
    for content, mtype in memories_to_add:
        mid = memorysql.add_memory(user_id, content, mtype)
        memory_ids.append(mid)
        print(f"  Stored [{mtype.value}]: {content[:60]}...")

    print(f"\n  Total memories written: {len(memory_ids)}")

    # ------------------------------------------------------------------
    # 4. Simulate a 3-turn conversation
    # ------------------------------------------------------------------
    print("\n=== [4] Simulate 3-turn conversation ===")

    turns: list[tuple[str, str]] = [
        (
            "Can you recommend some resources for learning asyncio?",
            "Sure! I'd suggest the official Python docs on asyncio, "
            "the 'Python Concurrency with asyncio' book by Matthew Fowler, "
            "and the FastAPI documentation — given your PyCon talk, "
            "you're probably familiar with some of these already.",
        ),
        (
            "What's the difference between async def and a normal function in terms of "
            "execution model?",
            "A regular function runs to completion before returning control. "
            "An async def function returns a coroutine object; it only runs "
            "when awaited inside an event loop. The loop can suspend it at "
            "every await point and resume another coroutine in the meantime.",
        ),
        (
            "Good summary. Could you give me a bullet-point cheat sheet?",
            "• async def declares a coroutine function.\n"
            "• await suspends the coroutine until the awaitable completes.\n"
            "• asyncio.run() is the entry point for async programs.\n"
            "• Tasks (asyncio.create_task) run coroutines concurrently.\n"
            "• Never call blocking I/O inside an async function without run_in_executor.",
        ),
    ]

    for user_msg, assistant_msg in turns:
        memorysql.add_message(session_id, "user", user_msg)
        memorysql.add_message(session_id, "assistant", assistant_msg)
        print(f"  user     : {user_msg[:70]}...")
        print(f"  assistant: {assistant_msg[:70]}...\n")

    # ------------------------------------------------------------------
    # 5. Retrieve relevant memories
    # ------------------------------------------------------------------
    print("\n=== [5] Retrieve memories for query ===")
    query = "What do I know about Priya's programming background and conference history?"
    print(f"  Query: {query!r}\n")

    results: list[Memory] = memorysql.retrieve(
        query,
        user_id,
        mode=RetrievalMode.HYBRID,
        top_k=4,
    )

    print(f"  Retrieved {len(results)} memories (HYBRID mode, top_k=4):")
    for i, mem in enumerate(results):
        _print_memory(i, mem)

    # ------------------------------------------------------------------
    # 6. Touch the top-ranked memory
    # ------------------------------------------------------------------
    print("\n=== [6] Touch the top-ranked memory ===")
    if results:
        top_memory = results[0]
        memorysql.touch(top_memory.id)
        print(f"  Touched memory ID: {top_memory.id}")
        print(f"  Content was: {top_memory.content!r}")
        print("  (access_count incremented and last_accessed_at refreshed in DB)")
    else:
        print("  No memories to touch.")

    # ------------------------------------------------------------------
    # 7. End the session
    # ------------------------------------------------------------------
    print("\n=== [7] End session ===")
    memorysql.end_session(session_id)
    print(f"  Session {session_id} ended (ended_at stamped in DB).")

    print("\n=== Demo complete ===\n")


if __name__ == "__main__":
    main()
