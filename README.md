# MemorySQL

> A Postgres-based memory layer for AI agents. Point it at a Postgres and an embedding API, call two functions, and your agent remembers.

## What it is

MemorySQL is a small library that turns Postgres (with the [pgvector](https://github.com/pgvector/pgvector) extension — a Postgres add-on that adds a `vector` column type and approximate-nearest-neighbour indexes) into the long-term memory layer for an AI agent. It is designed to work out of the box: install it, give it a Postgres connection and a Mistral API key, and the six public operations — `add_message`, `add_memory`, `retrieve`, `consolidate`, `touch`, `end_session` — are immediately useful from your agent loop. You should be able to go from `pip install` to a remembering agent in a few minutes, with no architectural decisions to make first.

It is **not** an LLM SDK wrapper, not a replacement for a dedicated vector database, and not a hosted service. It is a library you run against your own Postgres.

If you outgrow the defaults, every layer is swappable — embedder, retrieval weights, consolidation policies — but most users never need to touch any of it. The plug-and-play path is the primary path; customisation is there when you want it, not before.

## The problem it solves

AI agents forget. A conversation fits inside one session's context window; the next session starts blank. You can paper over this with longer contexts or hand-rolled prompt-stuffing, but neither survives a real product — eventually you need a place to *put* facts, events, and learned procedures, and a principled way to fetch the right ones back.

The existing options ask you to commit to a stack: LangChain memory, Letta's tiered OS-style architecture, Mem0, Zep. They are good systems, but each one is a framework with opinions. MemorySQL takes a smaller bet: the durable, queryable, indexed datastore most teams already run is Postgres. Add `pgvector`, a thoughtful schema, and a clean retrieval API, and you have a memory layer that is boring in the right way — easy to inspect with `psql`, easy to back up, easy to reason about.

## How it works

### Operations, not wrappers

The memory layer has zero dependency on any LLM SDK. You own your LLM call. MemorySQL exposes six public operations — `add_message`, `add_memory`, `retrieve`, `consolidate`, `touch`, `end_session` — and you wire them around whichever SDK you already use. The first four are the read/write workhorses; `touch(memory_id)` explicitly marks a memory as useful (which affects what eviction can sweep later); `end_session(session_id)` explicitly closes a session (which lets session-end summarisation and promotion fire). Operations are *what you call*; they are distinct from the **four retrieval primitives** (storage, recency, semantic, hybrid) described further down — those are *retrieval modes* you select via `retrieve(mode=...)`, not separate methods.

```python
relevant = memory.retrieve(query=user_message, user_id="sam", top_k=5)
response = client.chat.completions.create(...)   # your SDK, your call
memory.add_message(session_id=..., role="user", content=user_message)
memory.add_message(session_id=..., role="assistant", content=response_text)
```

This is the shape that LangGraph Store, Mem0 OSS, and Zep all converged on after the field tried SDK-specific wrappers and found them unmaintainable. It also matches Anthropic's Memory tool design and Letta's self-editing tiers. The convergence is on operations, not wrappers — and it gives you, the developer, control over *when* memory is read and written.

A `memory.turn(...)` context manager is provided for users who prefer one-liner ergonomics; it composes the same primitives.

### Defaults you don't need to think about

The defaults are real choices, not placeholders, and they are tuned for a sensible first run:

- **Embeddings.** Mistral's embedding API by default — competitive quality, predictable cost, easy to sign up.
- **Vector index.** HNSW with parameters chosen for high recall on the typical conversational-memory size range (thousands to low millions of memories per user).
- **Retrieval modes.** Recency, semantic, and hybrid all work without configuration. Hybrid weights are pre-tuned to the `0.7 * semantic + 0.3 * recency` mix that matches Zep's reported sweet spot for conversational memory.
- **Schema.** Three live tables (`sessions`, `messages`, `memories`) plus a `deleted_memories` audit table, and the indexes that back the four retrieval primitives — created by a single migration.
- **Eviction.** Old, never-touched memories move to the `deleted_memories` audit table rather than being hard-deleted — operational visibility into what got pruned, with no soft-delete clutter on the main table's hot retrieval paths.

You can override any of these. You should not have to.

### Bring your own embedder

MemorySQL ships with a Mistral default but does not depend on any particular provider. The embedder is a Protocol — implement `embed(text) -> list[float]` and a `dim: int` attribute, and MemorySQL uses it. Drop in OpenAI, Cohere, sentence-transformers, an on-prem Ollama instance, or your own. Pick the embedder that fits your constraints — cost, provider relationship, on-prem requirement, quality on your domain — and that is your model for that database. You are not locked to ours.

One thing to know: a database is built around a specific embedder. The vectors live in that model's vector space, so once the database has memories in it, you stay on the embedder it was built with. That is how vector embeddings work everywhere — it isn't a MemorySQL constraint, just a property of the technology worth naming once.

### Four retrieval primitives

MemorySQL ships four ways to ask "what's relevant?":

- **Storage** — durable persistence of messages and memories. Round-trip integrity is guaranteed; everything you write comes back exactly as it went in.
- **Recency retrieval** — the last *N* messages from a session, in reverse-chronological order, served by a composite B-tree index.
- **Semantic retrieval** — top-*K* memories by vector similarity, served by an HNSW (Hierarchical Navigable Small World — an approximate-nearest-neighbour graph index in pgvector) index over Mistral embeddings. HNSW gives you `O(log n)` lookup with high recall, no rebuilds.
- **Hybrid retrieval** — recency-weighted semantic search. Implemented as an HNSW over-fetch followed by an SQL re-rank in a CTE, because the naive single-`ORDER BY` approach can't use the vector index.

### Three memory types

Memories are tagged with one of three types, used to filter retrieval and to apply different lifecycle policies:

- **Semantic** — facts and preferences. *"User prefers Python over JavaScript."*
- **Episodic** — events with timestamps, including failures. *"On 2026-04-30, opening scanned PDFs with `pdfplumber.extract_text()` returned garbled output; switched to `pdf2image` + OCR and it worked."*
- **Procedural** — recurring patterns and learned workflows. *"Always show SQL before executing it."*

The episodic case earns its keep on the failure path: without a record of past mistakes, an agent will try the same wrong tool on the same wrong input forever. With episodic memory, retrieval can surface "I've seen this shape fail before" before the agent makes the call.

## Memory model — provenance

The three-type taxonomy is Tulving's (1972), imported into AI agents through the **CoALA paper** (Sumers et al., 2023, [arXiv 2309.02427](https://arxiv.org/abs/2309.02427)). We treat it as **organising vocabulary, not a cognitive claim** — the categories make retrieval and lifecycle policies easier to reason about; they are not an assertion about how human or machine memory "really" works. Alternative framings exist (Atkinson-Shiffrin's short-term/long-term split, Letta's OS-inspired tiers); CoALA's tripartite split was chosen because it maps cleanly onto the SQL we wanted to write.

## Architecture

Two diagrams capture the design:

- [`docs/architecture/component-diagram.md`](docs/architecture/component-diagram.md) — the components: public API, embedder boundary, retrieval services, and the v1.5 background workers (consolidation, eviction, summarisation, deduplication, promotion). Also shows the coordinator agent, which uses a plain `coordinator/scratchpad.md` file rather than its own database.
- [`docs/architecture/er-diagram.md`](docs/architecture/er-diagram.md) — the schema: four tables (`sessions`, `messages`, `memories`, and `deleted_memories` — the audit table for evicted memories), the columns that support v1.5 features without restructuring, and every index from the plan with a one-line justification.

Both diagrams are mutually consistent — every entity in the ER traces to a component, and every component that touches storage maps to an entity.

## Roadmap

**v1 core (shipped).** The four retrieval primitives — storage, recency, semantic, hybrid — over a single-instance Postgres + pgvector. Mistral embeddings by default, any embedder you bring via the Protocol. Real-data tests against a real Postgres and a real embedding API.

**v1.5 management features (shipped).** The five lifecycle features that turn a memory store into a memory *system*: promotion (session-end extraction of facts from messages), consolidation (clustering near-duplicate episodics into a high-confidence semantic memory — the headline feature), summarisation (rolling long sessions into a `sessions.summary` field), eviction (LRU-based, Ebbinghaus-inspired removal of stale memories), and deduplication (write-time check against existing embeddings). All five workers are shipped as plain callable functions. The v1 schema already has the columns these need — `consolidated_into_id`, `consolidated_from_ids`, `confidence`, `last_accessed_at`, `access_count`, `memory_type` — so v1.5 was additive, not a restructure.

**v2 deferred (named, not built).** Failure-driven memory — the agent stores a procedural lesson when it gets corrected, so it doesn't repeat the mistake. Memory-injection security hardening following the Memory Injection Attacks paper ([arXiv 2503.03704](https://arxiv.org/abs/2503.03704)). Multi-tenant isolation via a `tenant_id` column and row-level security. Memory export/import. These are real features we want eventually; naming them here keeps them deliberate deferrals rather than accidental gaps.

## Status

v1 and v1.5 are complete and fully tested. The library ships six public operations, five lifecycle workers, and a full automated test suite covering every operation against a real Postgres + pgvector instance. The design history is in [`docs/architecture/iteration-log.md`](docs/architecture/iteration-log.md).

## Using with your SDK

MemorySQL has zero dependency on any LLM SDK. You wire it around whichever SDK you already use. The `turn()` context manager is the one-liner path; the six operations let you wire memory explicitly.

### OpenAI

```python
from openai import OpenAI
import memorysql
from uuid import uuid4

client = OpenAI()
user_id, session_id = uuid4(), uuid4()

with memorysql.turn(session_id, user_id, user_message) as turn:
    context = "\n".join(m.content for m in turn.context)
    response = client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": f"Relevant memories:\n{context}"},
            {"role": "user", "content": user_message},
        ],
    )
    turn.record_assistant_response(response.choices[0].message.content)
```

### Anthropic

```python
import anthropic
import memorysql
from uuid import uuid4

client = anthropic.Anthropic()
user_id, session_id = uuid4(), uuid4()

with memorysql.turn(session_id, user_id, user_message) as turn:
    context = "\n".join(m.content for m in turn.context)
    response = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=1024,
        system=f"Relevant memories:\n{context}",
        messages=[{"role": "user", "content": user_message}],
    )
    turn.record_assistant_response(response.content[0].text)
```

### Without the context manager (explicit wiring)

```python
memorysql.add_message(session_id, "user", user_message)
memories = memorysql.retrieve(user_message, user_id, top_k=5)
context = "\n".join(m.content for m in memories)
# ... make your LLM call with context ...
memorysql.add_message(session_id, "assistant", assistant_response)
```

## Install / quickstart

**Prerequisites:** Postgres 15+ with [pgvector](https://github.com/pgvector/pgvector) installed, and a Mistral API key (or any embedder you supply).

```bash
pip install memorysql
```

Run the migration to create the schema:

```bash
psql "$DATABASE_URL" -f migrations/0001_initial.sql
```

Then in Python:

```python
import memorysql
from memorysql.embedder import MistralEmbedder

memorysql.configure(
    dsn="postgresql://user:password@localhost/mydb",
    embedder=MistralEmbedder(api_key="your-mistral-key"),
)
```

**Verify it works:**

```python
from uuid import uuid4
from memorysql.types import MemoryType

user_id = uuid4()
memorysql.add_memory(user_id, "User is learning European geography", MemoryType.SEMANTIC)
results = memorysql.retrieve("France geography", user_id, top_k=3)
print(results[0].content)  # "User is learning European geography"
```

## Future improvements

These are paths a user can take on top of MemorySQL that we deliberately don't build but actively support. Expanded continuously per plan Section 14 — when a v2-or-beyond idea surfaces during the build, it gets named here immediately rather than deferred to "polish."

- **LiteLLM as gateway.** Combine MemorySQL (memory operations, no LLM coupling) with [LiteLLM](https://github.com/BerriAI/litellm) (one OpenAI-compatible interface for 100+ providers) to get full LLM-provider freedom alongside MemorySQL's embedder freedom. We won't ship the integration; we'll document the recipe.

- **Auto-detect idle session timeout.** v1 requires an explicit `memory.end_session(session_id)` call to mark a session closed; a future improvement is a configurable idle detector ("session ends if no message for N minutes") that fires it automatically — affecting which sessions get auto-summarised and auto-promoted.

- **Auto-schedule for v1.5 functions.** v1.5 ships `consolidate / evict / summarize / dedupe_check / promote` as plain callable functions with no scheduler; a future improvement is a built-in scheduler (cron, `pg_cron`, or a small daemon) that runs them on a configurable cadence so users don't have to wire their own.

- **Re-embed migration script.** A utility shipped with the package that detects mismatches between the configured embedder and the `embedding_model` recorded on each row, and optionally re-embeds existing memories with the new model under full resync semantics — transactional, resumable, dry-runnable. Made possible (but not built) by the `embedding_model` column shipping in v1.

## Learnings

Captured continuously through the build, in keeping with plan Section 14's discipline — written down as they happen, not deferred to the end.

- **Plug-and-play first, customisation second.** The iter 1 README led with the modular architecture and buried "you can just use it" under abstractions. Iter 2 inverts this. Modularity *enables* customisation; it isn't the headline. The first impression a new reader should have is "I can run this in minutes," not "I can swap any layer." Most users never will.

- **Operations, not wrappers, as the integration shape.** Mem0 OSS, Zep, LangGraph Store, Anthropic's Memory tool, and Letta have all converged on this — exposing primitives the developer wires around their own LLM call, rather than wrapping a specific SDK. Resisting the "wrap an SDK" temptation pays compound dividends in dependency-light maintenance, and lets MemorySQL stay a memory layer instead of becoming a framework.

- **Scheduling is a deployment concern, not a capability.** Iter 1 bundled the v1.5 workers with a transport (LISTEN/NOTIFY) and a scheduler (cron); iter 2 stripped both out and exposed `consolidate / evict / summarize / dedupe_check / promote` as plain callable functions. *What* a worker does is the v1.5 capability and our job to ship; *when* it runs is a deployment concern users solve their own way — a `make consolidate` target, a systemd timer, a CI job, an external scheduler, or our own future scheduler if we choose to build one. Conflating the two locks users into our deployment opinions and inflates the v1.5 scope for no benefit.

- **README before code.** Drafting the README from the plan and architecture forced the design to be expressible in plain language. Where the README struggled to explain a thing, the underlying design needed sharpening — gaps in clarity surfaced as gaps in design. Worth doing again on every major iteration, not just at the end.

- **Internal vocabulary stays internal.** The plan and architecture docs use terms like "Pattern A" for the SDK-agnostic interface shape. The README explains the pattern in plain language without naming it, because a new reader doesn't benefit from the team's shorthand. Keeping internal and external vocabulary distinct is a small discipline that pays off every time a new engineer reads the public docs.

- **Walk the temporal dependency path, not just the topology.** Iter 1 had the coordinator agent dogfooding MemorySQL on its own Postgres — a strong narrative beat that collapsed in iter 2 under one question: what does the coordinator use *before* the library it would dogfood is built? The coordinator runs *during* the build of MemorySQL, so the dependency was impossible. The lesson is to ask, for every component, when it exists, when it runs, and what it depends on at that moment — strong narratives are not a substitute for the dependency check.

- **Speculative caching adds complexity without benefit.** Iter 1 placed an `lru_cache` shim inside the embedder boundary, on the theory that production might benefit. It wouldn't: real user inputs do not repeat, so the cache hit rate in production is zero by construction. The cache was solving a test-only problem (test fixtures *do* hit the same strings repeatedly), so iter 2 moved it to the test layer where the workload actually exists. Caches need a named hot path; if you can't point to one, the cache belongs wherever the path lives.

- **Audit-table eviction beats hard-delete and soft-delete.** Hard-deleting evicted memories loses operational visibility — you can't tell what got pruned or why. Soft-delete (a `deleted` flag on the live table) preserves visibility but pollutes every retrieval query with `WHERE deleted IS NULL` and risks accidental leaks if a query forgets it. Moving evicted rows to a `deleted_memories` audit table in a single transaction gives the clean main table *and* the audit trail; retention sweeps and "what got pruned last week?" queries become one-line range scans.

## Acknowledgements / inspiration

The design borrows shamelessly from the patterns the field has already settled on: LangChain's memory abstractions, LlamaIndex's retrieval composition, Letta's tiered self-editing memory, Mem0's operations-not-wrappers integration shape, and Zep's recency-weighted semantic search. MemorySQL is **not novel; correctly executed and well-tested** is the bar. The contribution is in the discipline — schema rigour, real-data tests, a clean SDK-agnostic interface — not the ideas.

## Authentication layer (memoryauth)

`memoryauth` is the security layer that turns single-user `memorysql` into a safely multi-user library. It adds GitHub OAuth login, signed JWT session tokens, a `users` / `external_identities` schema, and `ScopedMemory` — a context-binding wrapper that pre-scopes every memory call to one verified `User` so cross-user data leakage is structurally impossible at the database layer.

Install the auth layer alongside your preferred framework helper:

```bash
pip install memorysql[auth-fastapi]
# or
pip install memorysql[auth-flask]
```

Verify it works:

```bash
python -c "from memoryauth import auth, ScopedMemory, User; print('OK')"
```

```bash
uv run pytest tests/test_memoryauth_security.py -v -k "no_secret or frozen or state_mismatch or roundtrip"
```

```python
import os
os.environ["SESSION_SECRET"] = "test-secret-not-real-padded-to-32b"
from uuid import uuid4
from memoryauth import auth
user_id = uuid4()
token = auth.create_session_token(user_id)
claims = auth.verify_session_token(token)
assert claims["sub"] == str(user_id)
print("JWT roundtrip OK")
```

For wiring details see [`INTEGRATION.md`](INTEGRATION.md); for the security-test argument see [`VALIDATION.md`](VALIDATION.md).
