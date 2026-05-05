# MemorySQL — Postmortem

**Audience:** AI engineers picking this up for the first time.
**Length:** short. For the full schema rationale, see `docs/architecture/`.

---

## The problem

AI agents forget. Each session starts from a blank context window. The standard workarounds — longer contexts, prompt-stuffing — don't scale past a few sessions and give you no principled way to decide *which* facts are relevant *now*.

Most memory libraries solve this by tying you to a framework (LangChain, Letta, Mem0). MemorySQL takes a smaller bet: Postgres is already running in most teams' infra. Add `pgvector`, a thoughtful schema, and a retrieval API, and you have a memory layer that is boring in the right way — inspectable with `psql`, trivially backed up, and completely decoupled from whichever LLM SDK you use.

---

## What it does

Six public operations: `add_message`, `add_memory`, `retrieve`, `touch`, `end_session`, `consolidate`.

Three retrieval modes selectable per call: **recency** (B-tree, last-N ordered), **semantic** (HNSW vector search), **hybrid** (recency-weighted semantic, pre-tuned at 0.7 × semantic + 0.3 × recency).

Five background workers called explicitly by the developer: memory extraction from session transcripts, consolidation of near-duplicate episodics, summarisation of long sessions, eviction of stale memories, deduplication at write time.

---

## The interesting decisions

### Three memory types
Memories are tagged `SEMANTIC`, `EPISODIC`, or `PROCEDURAL` — borrowed from Tulving's cognitive taxonomy via the CoALA framework. This isn't a cognitive claim; it's useful vocabulary for lifecycle policy:

- **Procedural** preferences (e.g. *"always show SQL before executing"*) are injected once into the system prompt at session start. They don't change turn-to-turn.
- **Semantic and episodic** memories are fetched on demand via a `recall_memory` tool call when the model decides it needs prior context — rather than padding every prompt with retrieved context that may not be relevant.

The episodic type earns its keep specifically on the **failure path**: without a timestamped record of past mistakes, an agent will retry the same wrong tool on the same input forever. Episodic retrieval can surface "I've seen this shape fail" before the agent commits.

### No LLM SDK dependency
Workers that need language understanding (extraction, classification, summarisation) accept a plain `llm: Callable[[str], str]` argument. The library imports nothing from `openai`, `anthropic`, or any other SDK. The developer wraps their existing client in a lambda and passes it in. This keeps the dependency footprint at four packages and makes the library composable with any stack.

### Hybrid retrieval via over-fetch + re-rank
You can't combine `ORDER BY vector <-> $1` with a recency score in a single SQL query and still hit the vector index — Postgres will fall back to a sequential scan. The solution: over-fetch more candidates than needed using HNSW, then re-rank them in a CTE with the combined score. Two passes, both fast.

### Eviction to an audit table
Evicted memories go to `deleted_memories`, not a `deleted_at` column on the main table. This keeps the hot retrieval path free of `WHERE deleted_at IS NULL` noise and gives operational visibility into what was pruned and why — useful for debugging retrieval quality.

### Auth as a structural guarantee
`ScopedMemory` pre-scopes every memory call to one verified `User` object. Combined with a foreign-key constraint on `memories.user_id`, cross-user data leakage is impossible at the database layer — not just convention. The auth demo (`demos/auth/`) proves this with three deliberate attack attempts, each rejected.

---

## Limitations and open questions

**Contradiction detection doesn't work.** The deduplication worker uses cosine similarity to catch near-duplicates. It does not detect semantic contradictions. Two memories — *"user prefers Python"* and *"user prefers JavaScript"* — will both be stored if they're phrased differently. Fixing this requires an LLM comparison step or an entity-slot model. Currently unimplemented.

**Consolidation threshold is a guess.** The 0.85 cosine similarity threshold for clustering episodic memories was chosen heuristically with no tuning data. Too low → over-merges unrelated memories; too high → never fires. The right value is workload-dependent.

**HNSW is approximate.** Recall is high at the default index parameters but not 100%. A missed retrieval is a silent failure — the agent just doesn't get the relevant memory. There's no mechanism to detect or recover from this.

**Session closure is the developer's responsibility.** `end_session()` must be called explicitly. If a process crashes or a mobile client disconnects silently, `ended_at` is never stamped and extraction workers never fire for that session. There is no heartbeat or timeout mechanism.

**Embedder lock-in.** A database is built around one embedding model. Switching models means re-embedding every stored memory. This is inherent to vector search, not a MemorySQL flaw, but it has operational cost that's easy to underestimate at the start.

**Prompt injection surface.** Retrieving user-controlled content from memory and injecting it into prompts creates an attack surface. A malicious memory could influence agent behaviour. Hardening this (content sanitisation, injection-resistance prompting) is flagged for v2 but not implemented.

**No background scheduler.** Workers are plain callable functions — there is no built-in cron, task queue, or scheduler. Memory lifecycle management is opt-in. Easy to integrate with Celery, APScheduler, or a cron job, but the developer has to wire it.

---

## What worked well

The operations-not-wrappers design held up. Adding memory to an existing chatbot is genuinely three lines of code (retrieve, add_message × 2) with no architectural change required. The schema is stable, the retrieval is fast, and the test suite — which runs against a real Postgres and real embeddings — caught real bugs that mocked tests would have missed.
