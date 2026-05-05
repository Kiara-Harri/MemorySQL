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

import json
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


_RECALL_TOOL = {
    "type": "function",
    "function": {
        "name": "recall_memory",
        "description": (
            "Search the user's stored facts, past events, and learned heuristics. "
            "Returns scored results (cosine similarity 0-1). "
            "Quality gate: only use results above 0.7 similarity unless none exist.\n\n"
            "CALL THIS TOOL when:\n"
            "1. The user references prior context -- 'as I mentioned', 'remember when', "
            "'what did I say about...', 'the one we discussed'.\n"
            "2. The question is personal or preference-dependent.\n"
            "3. You are about to select a tool, especially for failure-prone tasks -- "
            "file processing (PDFs, images, audio), API calls, data extraction. "
            "Past failures are stored as heuristics. Always check before tool selection.\n"
            "4. You are about to make a recommendation that could be wrong without prior context.\n"
            "5. The user corrects you or expresses frustration -- there may be procedural "
            "memory about their preferences you missed.\n\n"
            "DO NOT call this tool for: general knowledge questions, pure reasoning tasks, "
            "greetings, or if you already retrieved memories this turn.\n\n"
            "QUALITY GATE: if all results score below 0.7, treat as 'nothing relevant'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to recall, in natural language"},
                "top_k": {"type": "integer", "default": 5, "description": "Max memories to return"},
                "memory_types": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["semantic", "episodic"]},
                    "default": ["semantic", "episodic"],
                    "description": "Filter memory types. Procedural is preloaded, not searchable here."
                }
            },
            "required": ["query"]
        }
    }
}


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
# Prompt construction
# ---------------------------------------------------------------------------

def _build_system_prompt(procedural: list[Memory]) -> str:
    parts = [
        "You are a knowledgeable technical assistant with persistent memory.",
        "",
        "RULES FOR USING MEMORY:",
        "- Never bring up past sessions or previous topics unprompted.",
        "- Use the recall_memory tool when you need context about this user.",
        "- Use memories silently: let them shape HOW you respond, not WHAT you talk about.",
        "",
    ]
    if procedural:
        parts.append("How this person prefers to be spoken to (apply immediately, silently):")
        for m in procedural:
            parts.append(f"  - {m.content}")
        parts.append("")
    else:
        parts.append("No procedural preferences stored yet.")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Tool execution + logging
# ---------------------------------------------------------------------------

def _execute_recall(query: str, top_k: int, memory_types_strs: list[str], user_id: UUID, turn_num: int) -> str:
    all_memories = memorysql.retrieve(query, user_id, mode=RetrievalMode.HYBRID, top_k=top_k)
    type_map = {"semantic": MemoryType.SEMANTIC, "episodic": MemoryType.EPISODIC}
    requested = {type_map[t] for t in memory_types_strs if t in type_map}
    memories = [m for m in all_memories if m.memory_type in requested]
    above = [m for m in memories if m.score is None or m.score >= 0.7]
    _log_recall(turn_num, query, memories, above)
    if above:
        return "\n".join(f"[{m.memory_type.value}] {m.content}" for m in above)
    return "No relevant memories found above threshold."


def _log_recall(turn_num: int, query: str, all_mem: list[Memory], above: list[Memory]) -> None:
    print(f"\n  [turn {turn_num}] recall_memory called")
    print(f"    query: \"{query}\"")
    if above:
        print(f"    results: {len(above)} above threshold")
        for i, m in enumerate(above, 1):
            score_str = f", score={m.score:.2f}" if m.score is not None else ""
            print(f"      {i}. \"{m.content}\" ({m.memory_type.value}{score_str})")
        print("    decision: used in response")
    else:
        scores = ", ".join(f"{m.score:.2f}" for m in all_mem[:3] if m.score is not None)
        print(f"    results: 0 above 0.7 threshold" + (f" (candidates: {scores})" if scores else ""))
        print("    decision: ignored -- proceeded without memory")


# ---------------------------------------------------------------------------
# LLM calls
# ---------------------------------------------------------------------------

def _chat(client: object, conversation: list, system_prompt: str, user_id: UUID, turn_num: int) -> str:
    from mistralai.client import Mistral
    assert isinstance(client, Mistral)
    messages = [{"role": "system", "content": system_prompt}] + conversation
    tool_called = False
    while True:
        response = client.chat.complete(
            model=CHAT_MODEL,
            messages=messages,
            tools=[_RECALL_TOOL],
            tool_choice="auto",
        )
        msg = response.choices[0].message
        if not msg.tool_calls:
            if not tool_called:
                print(f"\n  [turn {turn_num}] no recall -- answered from general knowledge")
            return (msg.content or "").strip()
        tool_called = True
        messages.append(msg)
        for tc in msg.tool_calls:
            if tc.function.name == "recall_memory":
                args = json.loads(tc.function.arguments)
                result = _execute_recall(
                    query=args["query"],
                    top_k=args.get("top_k", 5),
                    memory_types_strs=args.get("memory_types", ["semantic", "episodic"]),
                    user_id=user_id,
                    turn_num=turn_num,
                )
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.function.name,
                    "content": result,
                })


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
    system_prompt = _build_system_prompt(procedural)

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
                from memorysql import api as _api_ref
                conn = _api_ref._conn
                if conn is None:
                    print("  Error: DB connection not initialised.")
                else:
                    conn.rollback()  # clear any failed transaction state first
                    with conn.cursor() as cur:
                        cur.execute(
                            "DELETE FROM memories WHERE user_id = %s", (user_id,)
                        )
                        deleted = cur.rowcount
                    conn.commit()
                    print(f"  Cleared {deleted} memories. Run /memories to confirm.")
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
