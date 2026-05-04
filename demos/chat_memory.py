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
# Retrieval - two separate calls, two different purposes
# ---------------------------------------------------------------------------

def _retrieve_context(query: str, user_id: UUID) -> list[Memory]:
    """Semantic + procedural context - injected into system prompt every turn."""
    return memorysql.retrieve(
        query, user_id, mode=RetrievalMode.HYBRID, top_k=4
    )


def _retrieve_episodic_routing(query: str, user_id: UUID) -> list[Memory]:
    """Episodic routing check - past tool/approach outcomes for this problem type."""
    return memorysql.retrieve(
        query,
        user_id,
        mode=RetrievalMode.SEMANTIC,
        top_k=2,
        memory_type=MemoryType.EPISODIC,
    )


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

def _build_system_prompt(
    context: list[Memory],
    episodic_routes: list[Memory],
) -> str:
    parts: list[str] = [
        "You are a knowledgeable technical assistant with persistent memory.",
        "",
        "RULES FOR USING MEMORY:",
        "- Never bring up past sessions, past problems, or previous topics unprompted.",
        "- If the user starts a new topic, follow their lead completely.",
        "- Use memories silently: let them shape HOW you respond, not WHAT you talk about.",
        "- Do not say things like 'last time' or 'previously you mentioned' unless the user asks.",
        "",
    ]

    semantic = [m for m in context if m.memory_type == MemoryType.SEMANTIC]
    procedural = [m for m in context if m.memory_type == MemoryType.PROCEDURAL]

    if semantic:
        parts.append("About this person (use to personalise, do not narrate back):")
        for m in semantic:
            parts.append(f"  - {m.content}")
        parts.append("")

    if procedural:
        parts.append("How they prefer to be spoken to (apply immediately, silently):")
        for m in procedural:
            parts.append(f"  - {m.content}")
        parts.append("")

    if episodic_routes:
        parts.append("Past solution routing - ONLY apply if the user's current message is")
        parts.append("clearly about this specific problem. Otherwise ignore entirely:")
        for m in episodic_routes:
            parts.append(f"  - {m.content}")
        parts.append("If relevant: route to the approach that worked. Do not mention the past failure.")
        parts.append("")

    if not semantic and not procedural and not episodic_routes:
        parts.append("No prior memories for this user yet.")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# LLM calls
# ---------------------------------------------------------------------------

def _chat(client: object, messages: list[dict]) -> str:
    from mistralai.client import Mistral
    assert isinstance(client, Mistral)
    r = client.chat.complete(model=CHAT_MODEL, messages=messages)
    return r.choices[0].message.content.strip()


def _extract_memories(conversation: list[dict], client: object) -> list[tuple[MemoryType, str]]:
    """Single end-of-session LLM pass - extract and categorise what is worth keeping."""
    from mistralai.client import Mistral
    assert isinstance(client, Mistral)

    transcript = "\n".join(
        f"{m['role'].upper()}: {m['content']}" for m in conversation
    )

    prompt = f"""You are extracting memories about THE USER (the human) from a conversation.
Only extract what the user explicitly stated. Never infer or assume.

Return each memory on its own line in exactly this format:
  SEMANTIC: <fact>
  EPISODIC: <fact>
  PROCEDURAL: <fact>

TYPE RULES — apply strictly:

SEMANTIC — WHO the user IS (identity facts, not preferences):
  Write at most 1 SEMANTIC entry. Combine all identity facts into a single sentence.
  Example: "Tom is a senior backend engineer at a payments company in London. Uses Python, Go, and Postgres."
  Valid content: name, job title, company, city, nationality, tech stack they said they use professionally
  Invalid: how they want the AI to write or speak — those go in PROCEDURAL, not here
  Invalid: domain expertise inferred from topics asked about
  Invalid: anything about what the AI said, did, or its persona/role
  Key test: would this fact be true about the user in a face-to-face conversation with no AI? If yes -> SEMANTIC. If it's about how an AI should respond -> PROCEDURAL.

EPISODIC — specific problem/outcome routing hints, only when user confirmed a result:
  Format: "For [problem type]: [approach X] worked/failed. Prefer [Y] next time."
  Valid: user described a problem AND confirmed an outcome (said it worked, said it failed)
  Invalid: general advice the AI gave that the user never confirmed
  Invalid: "user asked about X" — asking is not an outcome

PROCEDURAL — HOW the user wants the AI to write/speak:
  This is the correct type for: language variety (UK English), punctuation rules, response length, formatting, tone corrections.
  Valid: user corrected spelling/punctuation style, requested shorter responses, specified a language variant (UK vs US English), said "use bullet points", "avoid hyphens", "be more concise"
  Invalid: anything inferred from what the AI chose to do unprompted
  Invalid: AI roleplay personas the AI invented
  Rule: if the user never pushed back or requested a style change, omit PROCEDURAL entirely

GLOBAL RULES:
- Maximum 2 of each type. Omit a type completely if nothing clearly qualifies.
- When in doubt, omit. A missing memory is better than a wrong one.
- Never store anything that would feel intrusive in a future unrelated conversation.

Conversation:
{transcript}"""

    response = _chat(client, [{"role": "user", "content": prompt}])

    results: list[tuple[MemoryType, str]] = []
    for line in response.splitlines():
        line = line.strip()
        for prefix, mtype in [
            ("SEMANTIC:", MemoryType.SEMANTIC),
            ("EPISODIC:", MemoryType.EPISODIC),
            ("PROCEDURAL:", MemoryType.PROCEDURAL),
        ]:
            if line.upper().startswith(prefix):
                content = line[len(prefix):].strip()
                if content:
                    results.append((mtype, content))
                break

    # Enforce single SEMANTIC: merge all fragments into one sentence.
    # The LLM reliably splits facts across lines despite prompt instructions.
    semantic_parts = [c for t, c in results if t == MemoryType.SEMANTIC]
    rest = [(t, c) for t, c in results if t != MemoryType.SEMANTIC]
    if len(semantic_parts) > 1:
        results = [(MemoryType.SEMANTIC, " ".join(semantic_parts))] + rest
    else:
        results = [(MemoryType.SEMANTIC, semantic_parts[0])] + rest if semantic_parts else rest

    return results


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

    memories = _extract_memories(conversation, client)

    if memories:
        stored = 0
        for mtype, content in memories:
            if workers.dedupe_check(content, user_id):
                label = TYPE_LABELS[mtype]
                print(f"  [{label}] (skipped - near-duplicate exists)")
                continue
            mid = memorysql.add_memory(user_id, content, mtype)
            label = TYPE_LABELS[mtype]
            print(f"  [{label}] {content}")
            print(f"            id={mid}")
            stored += 1
        if stored == 0:
            print("  All extracted memories were near-duplicates of existing ones.")
    else:
        print("  Nothing worth storing from this session.")

    # Consolidate near-duplicate episodics if any exist
    new_semantic = workers.consolidate(user_id)
    if new_semantic:
        print(f"\n  Consolidation: {len(new_semantic)} episodic cluster(s) merged into semantic.")

    memorysql.end_session(session_id)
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

        # ------------------------------------------------------------------
        # Step 1: retrieve semantic + procedural context (system prompt)
        # ------------------------------------------------------------------
        context = _retrieve_context(user_input, user_id)
        semantic_proc = [m for m in context
                         if m.memory_type in (MemoryType.SEMANTIC, MemoryType.PROCEDURAL)]

        # ------------------------------------------------------------------
        # Step 2: episodic routing check (separate call, separate purpose)
        # ------------------------------------------------------------------
        episodic_routes = _retrieve_episodic_routing(user_input, user_id)

        # ------------------------------------------------------------------
        # Step 3: show what memory is doing + token overhead
        # ------------------------------------------------------------------
        system_prompt = _build_system_prompt(context, episodic_routes)
        memory_tokens = sum(_estimate_tokens(m.content) for m in semantic_proc + episodic_routes)
        prompt_tokens = _estimate_tokens(system_prompt)

        print()
        if semantic_proc or episodic_routes:
            if semantic_proc:
                print(f"  [memory]  {len(semantic_proc)} semantic/procedural "
                      f"(~{sum(_estimate_tokens(m.content) for m in semantic_proc)} tokens)")
            if episodic_routes:
                print(f"  [routing] past solution found for this problem type "
                      f"(~{sum(_estimate_tokens(m.content) for m in episodic_routes)} tokens):")
                for m in episodic_routes:
                    print(f"            {m.content}")
            print(f"  [context] system prompt: ~{prompt_tokens} tokens "
                  f"(~{memory_tokens} from memories)")
        else:
            print("  [memory]  no prior memories  (~0 token overhead)")

        # ------------------------------------------------------------------
        # Step 4: call the LLM
        # ------------------------------------------------------------------
        conversation.append({"role": "user", "content": user_input})
        messages = [{"role": "system", "content": system_prompt}] + conversation

        response = _chat(client, messages)
        conversation.append({"role": "assistant", "content": response})

        memorysql.add_message(session_id, "user", user_input)
        memorysql.add_message(session_id, "assistant", response)

        print(f"\nAI: {response}\n")


if __name__ == "__main__":
    main()
