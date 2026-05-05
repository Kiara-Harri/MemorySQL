"""Cross-session memory demo - three memory types, two sessions.

Run this script twice to see what memory actually means:

  First run  (no prior memories):
    - Have a conversation about technical work
    - Mention something that fails and something that works
    - Correct the AI if it's too verbose or misses your style
    - Type /quit -> memories are extracted and stored by type

  Second run (memories exist):
    - AI already knows who you are          <- SEMANTIC
    - AI already writes in your style       <- PROCEDURAL
    - AI routes past a bad approach it      <- EPISODIC (routing layer)
      knows failed before

Memory types:
  SEMANTIC    stable facts about the person (name, role, stack)
  EPISODIC    tool and approach outcomes: what worked, what failed, for what problem type
              NOT personal events - this is an agent routing memory, not a diary
  PROCEDURAL  how this person prefers to be spoken to (inferred, not stated)

Commands:
  /memories   show all stored memories by type
  /quit       extract memories from this session and end

Required env vars:
  MEMORYSQL_TEST_DSN   postgresql://memorysql:memorysql@localhost:5433/memorysql
  Embedding_Model_API  your Mistral API key
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from uuid import UUID, uuid4

import chat_helpers

chat_helpers.load_dotenv()

import memorysql
from memorysql import workers
from memorysql.core import IngestService
from memorysql.embedder import MistralEmbedder
from memorysql.types import Memory, MemoryType, RetrievalMode


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

CHAT_MODEL = "mistral-small-latest"
USER_ID_FILE = Path(__file__).parent / ".memory_user_id"
SEP = "-" * 60

TYPE_LABELS = {
    MemoryType.SEMANTIC:    "SEMANTIC   ",
    MemoryType.EPISODIC:    "EPISODIC   ",
    MemoryType.PROCEDURAL:  "PROCEDURAL ",
}

# Rough token estimator: Mistral tokeniser averages ~4 chars/token.
def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        print(f"Error: {name!r} is not set.")
        sys.exit(1)
    return value


def _load_or_create_user_id() -> tuple[UUID, bool]:
    if USER_ID_FILE.exists():
        return UUID(USER_ID_FILE.read_text().strip()), False
    uid = uuid4()
    USER_ID_FILE.write_text(str(uid))
    return uid, True


def _count_memories(user_id: UUID) -> dict[str, int]:
    all_mems = memorysql.retrieve(
        "", user_id, mode=RetrievalMode.RECENCY, top_k=200
    )
    counts: dict[str, int] = {"semantic": 0, "episodic": 0, "procedural": 0}
    for m in all_mems:
        counts[m.memory_type.value] = counts.get(m.memory_type.value, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# Retrieval - procedural preload only (semantic/episodic fetched on demand)
# ---------------------------------------------------------------------------

def _load_procedural_context(user_id: UUID) -> list[Memory]:
    return memorysql.retrieve("", user_id, mode=RetrievalMode.RECENCY, top_k=50, memory_type=MemoryType.PROCEDURAL)


# ---------------------------------------------------------------------------
# LLM calls
# ---------------------------------------------------------------------------

def _chat(client: object, conversation: list, system_prompt: str, user_id: UUID, turn_num: int) -> str:
    from mistralai.client import Mistral
    assert isinstance(client, Mistral)
    recall_fn = lambda q, k: memorysql.retrieve(q, user_id, mode=RetrievalMode.HYBRID, top_k=k)
    messages = [{"role": "system", "content": system_prompt}] + conversation
    return chat_helpers.run_chat_turn(client, messages, recall_fn, CHAT_MODEL, turn_num)


# ---------------------------------------------------------------------------
# Session end
# ---------------------------------------------------------------------------

def _close_session(
    session_id: UUID,
    user_id: UUID,
    conversation: list[dict],
    client: object,
) -> None:
    if not conversation:
        memorysql.end_session(session_id)
        return

    print(f"\n{SEP}")
    print("  End of session - extracting memories...")
    print(SEP)

    from mistralai.client import Mistral
    assert isinstance(client, Mistral)

    def llm(prompt: str) -> str:
        r = client.chat.complete(
            model=CHAT_MODEL,
            messages=[{"role": "user", "content": prompt}],
        )
        return (r.choices[0].message.content or "").strip()

    memorysql.end_session(session_id)
    new_ids = workers.extract_memories(session_id, llm)

    if new_ids:
        print(f"  {len(new_ids)} new memories stored.")
    else:
        print("  Nothing new worth storing from this session.")

    print(f"\n  Session saved. Run again to continue with these memories.")
    print(SEP)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def main() -> None:
    dsn = _require_env("MEMORYSQL_TEST_DSN")
    api_key = _require_env("Embedding_Model_API")

    from mistralai.client import Mistral
    client = Mistral(api_key=api_key)

    memorysql.configure(dsn=dsn, embedder=MistralEmbedder(api_key=api_key))

    from memorysql import api as _api
    user_id, is_new = _load_or_create_user_id()
    session_id = IngestService(_api._conn, _api._embedder).insert_session(user_id)

    procedural = _load_procedural_context(user_id)
    system_prompt = chat_helpers.build_system_prompt(
        procedural,
        persona="You are a knowledgeable technical assistant with persistent memory.",
    )

    counts = _count_memories(user_id)
    total = sum(counts.values())

    print(f"\n{SEP}")
    print("  MemorySQL - Cross-Session Memory Demo")
    print(SEP)
    print(f"  User      : {user_id}")

    if total == 0:
        print("  Memory    : none (Session 1)")
        print("")
        print("  Talk about your work. Mention tools, problems, preferences.")
        print("  Correct the AI if it gets your style wrong.")
        print("  Type /quit when done - memories will be stored.")
    else:
        print(f"  Memory    : {counts['semantic']} semantic / "
              f"{counts['episodic']} episodic / "
              f"{counts['procedural']} procedural")
        print("  Session 2 - the AI already knows you.")

    print(f"  Commands  : /memories  /clear  /quit")
    print(SEP)
    print()

    conversation: list[dict] = []
    turn_num = 0

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            user_input = "/quit"

        if not user_input:
            continue

        # Normalise: strip again + lower for command matching
        cmd = user_input.strip().lower()

        if cmd == "/quit":
            _close_session(session_id, user_id, conversation, client)
            break

        if cmd == "/memories":
            all_mems = memorysql.retrieve(
                "", user_id, mode=RetrievalMode.RECENCY, top_k=200
            )
            print(f"\n{SEP}")
            if not all_mems:
                print("  No memories stored yet.")
            else:
                for mtype in [MemoryType.SEMANTIC, MemoryType.EPISODIC, MemoryType.PROCEDURAL]:
                    group = [m for m in all_mems if m.memory_type == mtype]
                    if group:
                        print(f"  {TYPE_LABELS[mtype].strip()}:")
                        for m in group:
                            lines = [l for l in m.content.splitlines() if l.strip()]
                            if lines:
                                print(f"    - {lines[0]}")
                                for line in lines[1:]:
                                    print(f"      {line}")
            print(SEP)
            print()
            continue

        if cmd in ("/clear-memories", "/clear"):
            print(f"\n{SEP}")
            try:
                deleted = chat_helpers.clear_memories(user_id)
                print(f"  Cleared {deleted} memories. Run /memories to confirm.")
                procedural = _load_procedural_context(user_id)
                system_prompt = chat_helpers.build_system_prompt(
                    procedural,
                    persona="You are a knowledgeable technical assistant with persistent memory.",
                )
            except Exception as exc:
                print(f"  Error clearing memories: {exc}")
            print(SEP)
            print()
            continue

        turn_num += 1

        conversation.append({"role": "user", "content": user_input})
        response = _chat(client, conversation, system_prompt, user_id, turn_num)
        conversation.append({"role": "assistant", "content": response})
        memorysql.add_message(session_id, "user", user_input)
        memorysql.add_message(session_id, "assistant", response)
        print(f"\nAI: {response}\n")


if __name__ == "__main__":
    main()
