"""Live chat demo — real conversations, real memories, shown in real time.

Each turn:
  1. Retrieves relevant memories from Postgres (real Mistral embeddings)
  2. Injects them into the system prompt
  3. Calls Mistral chat for the response
  4. Extracts memorable facts from the exchange and stores them as memories
  5. Prints every memory operation as it happens

Memories accumulate across runs: your user ID is saved to .chat_user_id
on the first run and reused on every subsequent run. This lets you see
memory build up over multiple conversations.

Commands (type at the prompt):
  /memories      — list all memories stored for your user
  /consolidate   — cluster near-duplicate episodics into semantic memories
  /quit          — end the session

Required environment variables:
  MEMORYSQL_TEST_DSN    — e.g. postgresql://memorysql:memorysql@localhost:5433/memorysql
  Embedding_Model_API   — Mistral API key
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


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

CHAT_MODEL = "mistral-small-latest"
USER_ID_FILE = Path(__file__).parent / ".chat_user_id"
TOP_K_RETRIEVE = 4
SEPARATOR = "-" * 60


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        print(f"\nError: {name!r} is not set.")
        sys.exit(1)
    return value


def _load_or_create_user_id() -> UUID:
    if USER_ID_FILE.exists():
        return UUID(USER_ID_FILE.read_text().strip())
    user_id = uuid4()
    USER_ID_FILE.write_text(str(user_id))
    return user_id


def _print_memory(mem: Memory, index: int) -> None:
    tag = f"[{mem.memory_type.value}]"
    marker = "*" if mem.access_count > 0 else " "
    print(f"  {marker} {index}. {tag:<12} {mem.content}")


def _show_memories(user_id: UUID) -> None:
    all_mems = memorysql.retrieve("", user_id, mode=RetrievalMode.RECENCY, top_k=100)
    if not all_mems:
        print("  (no memories stored yet)")
        return
    for i, mem in enumerate(all_mems, 1):
        _print_memory(mem, i)


# ---------------------------------------------------------------------------
# Core turn logic
# ---------------------------------------------------------------------------

def _retrieve_context(user_message: str, user_id: UUID) -> list[Memory]:
    memories = memorysql.retrieve(
        user_message, user_id, mode=RetrievalMode.HYBRID, top_k=TOP_K_RETRIEVE
    )
    return memories


def _build_system_prompt(memories: list[Memory]) -> str:
    if not memories:
        context = "No relevant memories found for this user yet."
    else:
        lines = "\n".join(f"- [{m.memory_type.value}] {m.content}" for m in memories)
        context = f"Relevant memories about this user:\n{lines}"

    return (
        "You are a helpful assistant with persistent memory. "
        "Use the memories below to personalise your response. "
        "Be natural — don't explicitly quote the memories back unless asked.\n\n"
        f"{context}"
    )


def _chat(client: object, messages: list[dict]) -> str:
    from mistralai.client import Mistral
    assert isinstance(client, Mistral)
    response = client.chat.complete(model=CHAT_MODEL, messages=messages)
    return response.choices[0].message.content


def _extract_facts(client: object, user_msg: str, assistant_msg: str) -> list[str]:
    """Ask the LLM to pull out 0-2 memorable facts from this exchange."""
    from mistralai.client import Mistral
    assert isinstance(client, Mistral)

    extraction_prompt = (
        "You extract memorable facts about a user from a conversation exchange.\n"
        "Rules:\n"
        "- Only extract facts ABOUT THE USER (preferences, background, goals, experiences).\n"
        "- Maximum 2 facts. Minimum 0.\n"
        "- Each fact must be a complete, standalone sentence.\n"
        "- If nothing is worth remembering, respond with exactly: NONE\n"
        "- Otherwise respond with one fact per line, each starting with FACT:\n\n"
        f"User said: {user_msg}\n"
        f"Assistant said: {assistant_msg}"
    )

    response = client.chat.complete(
        model=CHAT_MODEL,
        messages=[{"role": "user", "content": extraction_prompt}],
    )
    raw = response.choices[0].message.content.strip()

    if raw.upper() == "NONE":
        return []

    facts = []
    for line in raw.splitlines():
        line = line.strip()
        if line.upper().startswith("FACT:"):
            fact = line[5:].strip()
            if fact:
                facts.append(fact)
    return facts


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def main() -> None:
    dsn = _require_env("MEMORYSQL_TEST_DSN")
    api_key = _require_env("Embedding_Model_API")

    from mistralai.client import Mistral
    client = Mistral(api_key=api_key)

    embedder = MistralEmbedder(api_key=api_key)
    memorysql.configure(dsn=dsn, embedder=embedder)

    from memorysql import api as _api
    user_id = _load_or_create_user_id()
    session_id = IngestService(_api._conn, _api._embedder).insert_session(user_id)

    is_new_user = not memorysql.retrieve("", user_id, mode=RetrievalMode.RECENCY, top_k=1)

    print(f"\n{SEPARATOR}")
    print("  MemorySQL Live Chat")
    print(f"{SEPARATOR}")
    print(f"  User ID   : {user_id}")
    print(f"  Session   : {session_id}")
    if is_new_user:
        print("  Memory    : none yet - will build as you chat")
    else:
        existing = memorysql.retrieve("", user_id, mode=RetrievalMode.RECENCY, top_k=100)
        print(f"  Memory    : {len(existing)} stored memories from previous sessions")
    print(f"  Commands  : /memories  /consolidate  /quit")
    print(f"{SEPARATOR}\n")

    conversation: list[dict] = []

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            user_input = "/quit"

        if not user_input:
            continue

        # --- Commands ---
        if user_input == "/quit":
            memorysql.end_session(session_id)
            print(f"\n{SEPARATOR}")
            print("  Session ended. Memories saved to Postgres.")
            print(f"  Run again to continue - your user ID is remembered.")
            print(f"{SEPARATOR}\n")
            break

        if user_input == "/memories":
            print(f"\n{SEPARATOR}")
            print("  All stored memories (★ = touched at least once):")
            _show_memories(user_id)
            print(f"{SEPARATOR}\n")
            continue

        if user_input == "/consolidate":
            print(f"\n{SEPARATOR}")
            print("  Clustering near-duplicate episodics...")
            new_ids = workers.consolidate(user_id)
            if new_ids:
                print(f"  Merged into {len(new_ids)} new semantic memory(ies).")
            else:
                print("  Nothing to consolidate yet.")
            print(f"{SEPARATOR}\n")
            continue

        # --- Normal turn ---

        # Step 1: retrieve
        print(f"\n  [memory] searching...")
        memories = _retrieve_context(user_input, user_id)
        if memories:
            print(f"  [memory] {len(memories)} relevant memories found:")
            for m in memories:
                print(f"           · [{m.memory_type.value}] {m.content}")
            # Touch the top result to mark it used
            memorysql.touch(memories[0].id)
        else:
            print(f"  [memory] no relevant memories yet")

        # Step 2: build prompt and call LLM
        system_prompt = _build_system_prompt(memories)
        conversation.append({"role": "user", "content": user_input})

        full_messages = [{"role": "system", "content": system_prompt}] + conversation

        print()
        assistant_response = _chat(client, full_messages)
        conversation.append({"role": "assistant", "content": assistant_response})
        print(f"AI: {assistant_response}")

        # Step 3: store the exchange as a message pair
        memorysql.add_message(session_id, "user", user_input)
        memorysql.add_message(session_id, "assistant", assistant_response)

        # Step 4: extract and store memorable facts
        print(f"\n  [memory] extracting facts from this exchange...")
        facts = _extract_facts(client, user_input, assistant_response)
        if facts:
            for fact in facts:
                mid = memorysql.add_memory(user_id, fact, MemoryType.EPISODIC)
                print(f"  [memory] stored: {fact!r}")
                print(f"           id={mid}")
        else:
            print(f"  [memory] nothing memorable extracted")
        print()


if __name__ == "__main__":
    main()
