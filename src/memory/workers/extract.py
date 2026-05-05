"""extract — end-of-session LLM pass that writes typed memories to the DB."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import psycopg

from memory.exceptions import MemorySQLError
from memory.types import MemoryType
from memory.workers._shared import _state

_EXTRACTION_PROMPT = """\
You are extracting memories about THE USER (the human) from a conversation.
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
  Valid: user corrected spelling/punctuation style, requested shorter responses, specified a language variant, said "use bullet points", "avoid hyphens", "be more concise"
  Invalid: anything inferred from what the AI chose to do unprompted
  Invalid: AI roleplay personas the AI invented
  Rule: if the user never pushed back or requested a style change, omit PROCEDURAL entirely

GLOBAL RULES:
- Maximum 2 of each type. Omit a type completely if nothing clearly qualifies.
- When in doubt, omit. A missing memory is better than a wrong one.
- Never store anything that would feel intrusive in a future unrelated conversation.

Conversation:
{transcript}"""


def _parse_extraction(response: str) -> list[tuple[MemoryType, str]]:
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

    # LLMs reliably split SEMANTIC facts across multiple lines despite the
    # prompt. Merge all fragments into one sentence so only one row is stored.
    semantic_parts = [c for t, c in results if t == MemoryType.SEMANTIC]
    rest = [(t, c) for t, c in results if t != MemoryType.SEMANTIC]
    if len(semantic_parts) > 1:
        return [(MemoryType.SEMANTIC, " ".join(semantic_parts))] + rest
    return ([(MemoryType.SEMANTIC, semantic_parts[0])] + rest) if semantic_parts else rest


def extract_memories(session_id: UUID, llm: Callable[[str], str]) -> list[UUID]:
    """Extract and store typed memories from a completed session.

    Reads the session's messages, runs a single LLM pass to classify what is
    worth keeping (SEMANTIC / EPISODIC / PROCEDURAL), deduplicates against
    existing memories, writes survivors, then consolidates episodics.

    The caller supplies `llm` — a callable that takes a prompt string and
    returns the model's text response. This library never imports an LLM SDK.

    Returns the ids of the newly stored memories (duplicates are skipped and
    not included). Typically called immediately after `end_session(session_id)`.
    """
    conn, _ = _state()

    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id FROM sessions WHERE id = %s", (session_id,)
            )
            row = cur.fetchone()
            if row is None:
                raise MemorySQLError(f"extract_memories: session {session_id} not found")
            user_id: UUID = row[0]

            cur.execute(
                "SELECT role, content FROM messages "
                "WHERE session_id = %s ORDER BY created_at ASC",
                (session_id,),
            )
            message_rows = cur.fetchall()
    except psycopg.Error as exc:
        raise MemorySQLError(f"extract_memories fetch failed: {exc}") from exc

    if not message_rows:
        return []

    transcript = "\n".join(
        f"{role.upper()}: {content}" for role, content in message_rows
    )
    response = llm(_EXTRACTION_PROMPT.format(transcript=transcript))
    candidates = _parse_extraction(response)

    from memory import api
    from memory.workers.dedupe import dedupe_check
    from memory.workers.consolidate import consolidate

    new_ids: list[UUID] = []
    for mtype, content in candidates:
        if dedupe_check(content, user_id):
            continue
        new_ids.append(api.add_memory(user_id, content, mtype))

    consolidate(user_id)
    return new_ids
