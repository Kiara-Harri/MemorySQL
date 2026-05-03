# MemorySQL

> A Postgres-based memory layer for AI agents. Point it at a Postgres and an embedding API, call two functions, and your agent remembers.

## What it is

MemorySQL is a small library that turns Postgres (with the [pgvector](https://github.com/pgvector/pgvector) extension — a Postgres add-on that adds a `vector` column type and approximate-nearest-neighbour indexes) into the long-term memory layer for an AI agent. It is designed to work out of the box: install it, give it a Postgres connection and a Mistral API key, and the four core operations — `add_message`, `add_memory`, `retrieve`, `consolidate` — are immediately useful from your agent loop. You should be able to go from `pip install` to a remembering agent in a few minutes, with no architectural decisions to make first.

It is **not** an LLM SDK wrapper, not a replacement for a dedicated vector database, and not a hosted service. It is a library you run against your own Postgres.

If you outgrow the defaults, every layer is swappable — embedder, retrieval weights, consolidation policies — but most users never need to touch any of it. The plug-and-play path is the primary path; customisation is there when you want it, not before.

## The problem it solves

AI agents forget. A conversation fits inside one session's context window; the next session starts blank. You can paper over this with longer contexts or hand-rolled prompt-stuffing, but neither survives a real product — eventually you need a place to *put* facts, events, and learned procedures, and a principled way to fetch the right ones back.

The existing options ask you to commit to a stack: LangChain memory, Letta's tiered OS-style architecture, Mem0, Zep. They are good systems, but each one is a framework with opinions. MemorySQL takes a smaller bet: the durable, queryable, indexed datastore most teams already run is Postgres. Add `pgvector`, a thoughtful schema, and a clean retrieval API, and you have a memory layer that is boring in the right way — easy to inspect with `psql`, easy to back up, easy to reason about.

## How it works

### Operations, not wrappers

The memory layer has zero dependency on any LLM SDK. You own your LLM call. MemorySQL exposes operations — `add_message`, `add_memory`, `retrieve`, `consolidate` — and you wire them around whichever SDK you already use.

```python
# Intended API — not yet implemented (Phase 4 build)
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
- **Schema.** Three tables (`sessions`, `messages`, `memories`) and the indexes that back the four retrieval primitives — created by a single migration.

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

- [`docs/architecture/component-diagram.md`](docs/architecture/component-diagram.md) — the components: public API, embedder boundary, retrieval services, and the v1.5 background workers (consolidation, eviction, summarisation, deduplication, promotion). Also shows where the coordinator agent sits, with its own separate Postgres database.
- [`docs/architecture/er-diagram.md`](docs/architecture/er-diagram.md) — the schema: three tables (`sessions`, `messages`, `memories`), the columns that support v1.5 features without restructuring, and every index from the plan with a one-line justification.

Both diagrams are mutually consistent — every entity in the ER traces to a component, and every component that touches storage maps to an entity.

## Roadmap

**v1 core (in progress).** The four retrieval primitives — storage, recency, semantic, hybrid — over a single-instance Postgres + pgvector. Mistral embeddings by default, any embedder you bring via the Protocol. Real-data tests against a real Postgres and a real embedding API. This is the bar for "demonstrably works."

**v1.5 management features (next).** The five lifecycle features that turn a memory store into a memory *system*: promotion (session-end extraction of facts from messages), consolidation (clustering near-duplicate episodics into a high-confidence semantic memory — the headline feature), summarisation (rolling long sessions into a `sessions.summary` field), eviction (LRU-based, Ebbinghaus-inspired removal of stale memories), and deduplication (write-time check against existing embeddings). The v1 schema already has the columns these need — `consolidated_into_id`, `consolidated_from_ids`, `confidence`, `last_accessed_at`, `access_count`, `memory_type` — so v1.5 is additive, not a restructure.

**v2 deferred (named, not built).** Failure-driven memory — the agent stores a procedural lesson when it gets corrected, so it doesn't repeat the mistake. Memory-injection security hardening following the Memory Injection Attacks paper ([arXiv 2503.03704](https://arxiv.org/abs/2503.03704)). Multi-tenant isolation via a `tenant_id` column and row-level security. Memory export/import. These are real features we want eventually; naming them here keeps them deliberate deferrals rather than accidental gaps.

## Status

Phase 1 architecture complete; Phase 2 scaffolding (directory tree, stub modules, SQL migration) is next. **No runtime code yet.** The single source of truth for design decisions is [`docs/architecture/iteration-log.md`](docs/architecture/iteration-log.md), which records what changed each iteration and why, plus the open concerns flagged for review.

## Using with your SDK

*TBD — produced in Phase 7 once v1 lands. Will show 5-line examples for OpenAI, Anthropic, and LangChain demonstrating the same memory API across three different LLM calls.*

## Install / quickstart

*TBD — produced in Phase 7 once Docker compose + migrations land. Will require Postgres + pgvector + a Mistral API key (or any embedder you supply).*

## Future improvements

These are paths a user can take on top of MemorySQL that we deliberately don't build but actively support. Expanded continuously per plan Section 14 — when a v2-or-beyond idea surfaces during the build, it gets named here immediately rather than deferred to "polish."

- **LiteLLM as gateway.** Combine MemorySQL (memory operations, no LLM coupling) with [LiteLLM](https://github.com/BerriAI/litellm) (one OpenAI-compatible interface for 100+ providers) to get full LLM-provider freedom alongside MemorySQL's embedder freedom. We won't ship the integration; we'll document the recipe.

## Learnings

Captured continuously through the build, in keeping with plan Section 14's discipline — written down as they happen, not deferred to the end.

- **Plug-and-play first, customisation second.** The iter 1 README led with the modular architecture and buried "you can just use it" under abstractions. Iter 2 inverts this. Modularity *enables* customisation; it isn't the headline. The first impression a new reader should have is "I can run this in minutes," not "I can swap any layer." Most users never will.

- **Operations, not wrappers, as the integration shape.** Mem0 OSS, Zep, LangGraph Store, Anthropic's Memory tool, and Letta have all converged on this — exposing primitives the developer wires around their own LLM call, rather than wrapping a specific SDK. Resisting the "wrap an SDK" temptation pays compound dividends in dependency-light maintenance, and lets MemorySQL stay a memory layer instead of becoming a framework.

- **Two databases in one Postgres container** for the application and the coordinator. Two-schemas in one database has `search_path` failure modes; two separate containers adds operational ceremony with no benefit at this scale. The middle ground gives full namespace isolation at zero extra infrastructure cost. Recorded in the iteration log because the plan named the requirement (separate database) but not the placement.

- **Workers via Postgres `LISTEN`/`NOTIFY` + cron, no message broker.** For a single-instance, low-scale v1.5, Redis or Celery is unjustified ceremony. Postgres already has a working pub/sub mechanism — using it is the boring, debuggable choice and makes the deployment story a single `docker compose up`. Documented as a deliberate scope cut so a later reviewer doesn't re-litigate it.

- **README before code.** Drafting the README from the plan and architecture forced the design to be expressible in plain language. Where the README struggled to explain a thing, the underlying design needed sharpening — gaps in clarity surfaced as gaps in design. Worth doing again on every major iteration, not just at the end.

- **Internal vocabulary stays internal.** The plan and architecture docs use terms like "Pattern A" for the SDK-agnostic interface shape. The README explains the pattern in plain language without naming it, because a new reader doesn't benefit from the team's shorthand. Keeping internal and external vocabulary distinct is a small discipline that pays off every time a new engineer reads the public docs.

## Acknowledgements / inspiration

The design borrows shamelessly from the patterns the field has already settled on: LangChain's memory abstractions, LlamaIndex's retrieval composition, Letta's tiered self-editing memory, Mem0's operations-not-wrappers integration shape, and Zep's recency-weighted semantic search. MemorySQL is **not novel; correctly executed and well-tested** is the bar. The contribution is in the discipline — schema rigour, real-data tests, a clean SDK-agnostic interface — not the ideas.
