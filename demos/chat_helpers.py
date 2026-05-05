"""Shared helpers for MemorySQL chat demos.

Import this module to build your own memory-enabled chat loop:

    from chat_helpers import (
        load_dotenv, load_procedural_context, build_system_prompt,
        run_chat_turn, clear_memories, RECALL_TOOL,
    )

The key abstraction is RecallFn = Callable[[str, int], list[Memory]].
Pass a lambda that wraps your retrieval:

    # Direct API
    recall_fn = lambda q, k: memorysql.retrieve(q, user_id, mode=RetrievalMode.HYBRID, top_k=k)

    # ScopedMemory
    recall_fn = lambda q, k: scoped.retrieve(q, mode=RetrievalMode.HYBRID, top_k=k)

Then call run_chat_turn(client, messages, recall_fn, model, turn_num) each turn.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

from memorysql.types import Memory, MemoryType

# Type aliases - document the callable contracts for users building integrations.
RecallFn = Callable[[str, int], list[Memory]]   # (query, top_k) -> memories (hybrid, no procedural)
RecencyFn = Callable[[int], list[Memory]]        # (top_k,) -> memories ordered by recency (all types)


def load_dotenv(env_file: Path | None = None) -> None:
    """Load a .env file into os.environ, skipping already-set keys.

    Defaults to the .env two directories above this file (repo root).
    """
    if env_file is None:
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


# ---------------------------------------------------------------------------
# Tool definition
# ---------------------------------------------------------------------------

RECALL_TOOL: dict[str, Any] = {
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
                "query": {
                    "type": "string",
                    "description": "What to recall, in natural language",
                },
                "top_k": {
                    "type": "integer",
                    "default": 5,
                    "description": "Max memories to return",
                },
                "memory_types": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["semantic", "episodic"]},
                    "default": ["semantic", "episodic"],
                    "description": (
                        "Filter memory types. Procedural memories are preloaded "
                        "into the system prompt and are not searchable here."
                    ),
                },
            },
            "required": ["query"],
        },
    },
}


# ---------------------------------------------------------------------------
# Procedural context
# ---------------------------------------------------------------------------

def load_procedural_context(recency_fn: RecencyFn) -> list[Memory]:
    """Return only PROCEDURAL memories from a recency-ordered fetch.

    Args:
        recency_fn: callable ``(top_k: int) -> list[Memory]`` that fetches
            memories in recency order across all types.  Wrap your retrieval:

            # Direct API
            lambda k: memorysql.retrieve("", user_id, mode=RetrievalMode.RECENCY, top_k=k)

            # ScopedMemory
            lambda k: scoped.retrieve("", mode=RetrievalMode.RECENCY, top_k=k)
    """
    return [m for m in recency_fn(200) if m.memory_type == MemoryType.PROCEDURAL]


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

_DEFAULT_PERSONA = "You are a helpful assistant with a persistent memory layer."

def build_system_prompt(procedural: list[Memory], *, persona: str | None = None) -> str:
    """Build a system prompt with PROCEDURAL preferences baked in.

    Args:
        procedural: list of PROCEDURAL Memory objects (from load_procedural_context).
        persona: opening sentence describing the assistant's role.
            Defaults to a generic helpful-assistant description.
    """
    parts = [
        persona or _DEFAULT_PERSONA,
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
# Retrieval logging
# ---------------------------------------------------------------------------

def log_recall_decision(
    turn_num: int,
    query: str,
    all_mem: list[Memory],
    above: list[Memory],
) -> None:
    """Print the retrieval decision for a single recall_memory call."""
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
        suffix = f" (candidates: {scores})" if scores else ""
        print(f"    results: 0 above 0.7 threshold{suffix}")
        print("    decision: ignored -- proceeded without memory")


# ---------------------------------------------------------------------------
# Tool execution
# ---------------------------------------------------------------------------

_TYPE_MAP = {"semantic": MemoryType.SEMANTIC, "episodic": MemoryType.EPISODIC}


def execute_recall(
    query: str,
    top_k: int,
    memory_types_strs: list[str],
    recall_fn: RecallFn,
    turn_num: int,
) -> str:
    """Execute a recall_memory tool call; return a formatted result string.

    Args:
        query: the search query from the model's tool call.
        top_k: max memories to retrieve.
        memory_types_strs: list of "semantic" / "episodic" strings from tool args.
        recall_fn: callable ``(query: str, top_k: int) -> list[Memory]``.
            Should search HYBRID mode. Procedural filtering is applied here.
        turn_num: current turn number (for the decision log).
    """
    all_memories = recall_fn(query, top_k)
    requested = {_TYPE_MAP[t] for t in memory_types_strs if t in _TYPE_MAP}
    memories = [m for m in all_memories if m.memory_type in requested]
    above = [m for m in memories if m.score is None or m.score >= 0.7]
    log_recall_decision(turn_num, query, memories, above)
    if above:
        return "\n".join(f"[{m.memory_type.value}] {m.content}" for m in above)
    return "No relevant memories found above threshold."


# ---------------------------------------------------------------------------
# Chat tool loop
# ---------------------------------------------------------------------------

def run_chat_turn(
    client: Any,
    messages: list[dict],
    recall_fn: RecallFn,
    model: str,
    turn_num: int,
) -> str:
    """Run the Mistral tool loop for one user turn.

    Calls the model repeatedly until it produces a final text response
    (no more tool calls).  Handles ``recall_memory`` tool calls inline
    using ``recall_fn``.

    Args:
        client: a Mistral client instance (``mistralai.client.Mistral``).
        messages: the full message list to send, including the system prompt
            and all prior turns.  The current user message must already be
            appended before calling this function.
        recall_fn: ``(query: str, top_k: int) -> list[Memory]`` - wraps your
            retrieval call.
        model: Mistral model name, e.g. ``"mistral-small-latest"``.
        turn_num: current turn number, used in decision logs.

    Returns:
        The model's final text reply as a plain string.
    """
    tool_called = False
    while True:
        response = client.chat.complete(
            model=model,
            messages=messages,
            tools=[RECALL_TOOL],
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
                result = execute_recall(
                    query=args["query"],
                    top_k=args.get("top_k", 5),
                    memory_types_strs=args.get("memory_types", ["semantic", "episodic"]),
                    recall_fn=recall_fn,
                    turn_num=turn_num,
                )
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.function.name,
                    "content": result,
                })


# ---------------------------------------------------------------------------
# Memory management
# ---------------------------------------------------------------------------

def clear_memories(user_id: UUID) -> int:
    """Delete all memories for ``user_id`` using the configured memorysql connection.

    Returns the number of rows deleted.
    Raises ``RuntimeError`` if memorysql has not been configured yet.
    """
    from memorysql import api as _api
    conn = _api._conn
    if conn is None:
        raise RuntimeError("Call memorysql.configure() before clear_memories().")
    conn.rollback()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM memories WHERE user_id = %s", (user_id,))
        deleted = cur.rowcount
    conn.commit()
    return deleted
