# Learnings — MemorySQL

Things tried, revised, and the reasoning behind each decision. Kept separate from
`KNOWN_LIMITATIONS.md` (which covers library boundaries) — this covers experiments
that failed and the implementation lessons they produced.

---

## Contradiction detection via negative cosine similarity

**What we tried:** Detect contradicting memories by checking whether the cosine
similarity between a new embedding and an existing one is negative (`< 0`). A
negative dot product would mean the vectors point in opposite geometric directions —
a strong contradiction signal in theory.

**Why it doesn't work:** Modern transformer embeddings (Mistral, OpenAI, etc.) suffer
from anisotropy. Vectors cluster in a narrow positive cone in high-dimensional space,
so pairwise dot products between natural language sentences are almost always positive —
even for semantically opposite content. "I like Python" and "I hate Python" produce
embeddings that are *close together* in this space (same topic, same syntax), not
antipodal. The `< 0` threshold never fires in practice.

**What to try instead:**
- **LLM-based check** — pass the new memory and retrieved candidates to the model and
  ask whether any contradict. Reliable but costs one extra LLM call.
- **Entity/slot modelling** — enforce one memory per topic key so storing a new one
  overwrites the old. Works for structured facts (preferences, identity) but not
  open-ended memories.

---

## Extraction logic belongs in the library, not in demos

**What we tried:** Putting session memory extraction (the end-of-session LLM pass that
parses SEMANTIC / EPISODIC / PROCEDURAL lines and writes survivors to the DB) directly
in `demos/chat_memory.py`.

**Why it was wrong:** Code in `demos/` is not importable by library users. Any
application wanting the same extraction behaviour would have to copy-paste it. That
defeats the point of shipping a library.

**Resolution:** Moved the extraction prompt, parser, dedupe gate, and store pipeline
into `memorysql.workers.extract_memories(session_id, llm)`. The demo now calls one
library function; any other application can do the same.

---

## `apply_migrations` must exclude `_down.sql` files

**What happened:** `apply_migrations` globbed `*.sql` in the migrations directory.
After adding `0002_auth_down.sql`, the migration runner applied the down migration
immediately after the up migration, reversing the schema in the same run.

**Fix:** Filter on load:
```python
sorted(f for f in target_dir.glob("*.sql") if not f.name.endswith("_down.sql"))
```

The convention is: up migrations are `NNNN_name.sql`; down migrations are
`NNNN_name_down.sql`. Only up files should be applied by `apply_migrations`.

---

## Mistral SDK import path

`from mistralai import Mistral` raises `ImportError` on the v2 SDK. The correct path is:

```python
from mistralai.client import Mistral
```

This applies to the demos and any application code. Library code (`src/memorysql/`)
does not import the Mistral SDK at all (Pattern A).

---

## Pattern A — no LLM SDK in the library

Workers that need an LLM (`summarize`, `extract_memories`, `classify_memory`, `promote`)
accept a `llm: Callable[[str], str]` parameter. The library never imports `mistralai`,
`anthropic`, or any other SDK.

This felt restrictive at design time but works cleanly in practice. The caller wraps
their model client in a one-liner lambda and passes it in. Benefits:

- Users can swap models without touching library code.
- Library has no model-vendor dependency in `pyproject.toml`.
- Prompts stay in the library; the HTTP call stays in the application.
