"""classify — ask the LLM to classify text into SEMANTIC / EPISODIC / PROCEDURAL."""

from __future__ import annotations

from collections.abc import Callable

from memory.types import MemoryType

_CLASSIFY_PROMPT = """\
Classify the following text into exactly one memory type.

SEMANTIC   — a fact about who the user IS: identity, opinions, tool preferences, tech stack.
             Key test: would this be true about the user in a face-to-face conversation with no AI present?
             Examples: "prefers Python over JavaScript", "works at a fintech startup", "thinks Postgres is better than MySQL", "Python is the best language"

EPISODIC   — a specific problem/outcome pair: what worked or failed for a concrete task.
             Examples: "pdfplumber failed on scanned PDFs", "FastAPI worked well for this project"

PROCEDURAL — an instruction about how the AI should write or behave: style, tone, format, language variant.
             Key test: is this telling the AI how to respond, rather than stating a fact about the user?
             Examples: "I prefer when you use bullet points", "I like it when you skip the preamble", "be more concise", "use UK English", "avoid hyphens"

Reply with a single word: SEMANTIC, EPISODIC, or PROCEDURAL.

Text: {content}"""


def classify_memory(content: str, llm: Callable[[str], str]) -> MemoryType:
    """Ask the LLM to classify a single piece of text into SEMANTIC / EPISODIC / PROCEDURAL.

    Defaults to SEMANTIC if the response cannot be parsed. The caller
    supplies `llm` — a `(prompt: str) -> str` callable wrapping their model client.
    """
    response = llm(_CLASSIFY_PROMPT.format(content=content)).strip().upper()
    if "EPISODIC" in response:
        return MemoryType.EPISODIC
    if "PROCEDURAL" in response:
        return MemoryType.PROCEDURAL
    return MemoryType.SEMANTIC
