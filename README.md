# MemorySQL

> A Postgres-based memory layer for AI agents. You already have a database; here's how to make it remember.

## What it is

MemorySQL is a small library that turns Postgres (with the [pgvector](https://github.com/pgvector/pgvector) extension — a Postgres add-on that adds a `vector` column type and approximate-nearest-neighbour indexes) into the long-term memory layer for an AI agent. It exposes a handful of operations — store a message, store a memory, retrieve relevant context, consolidate near-duplicate memories — that you wire into your own agent loop, around your own LLM call.

It is **not** an LLM SDK wrapper, not a replacement for a dedicated vector database, and not a hosted service. It is a library you run against your own Postgres.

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

**v1 core (in progress).** The four retrieval primitives — storage, recency, semantic, hybrid — over a single-instance Postgres + pgvector. Pluggable embedder (Mistral by default) defined as a Protocol so users can swap in OpenAI, Cohere, sentence-transformers, or their own. Real-data tests against a real Postgres and a real embedding API. This is the bar for "demonstrably works."

**v1.5 management features (next).** The five lifecycle features that turn a memory store into a memory *system*: promotion (session-end extraction of facts from messages), consolidation (clustering near-duplicate episodics into a high-confidence semantic memory — the headline feature), summarisation (rolling long sessions into a `sessions.summary` field), eviction (LRU-based, Ebbinghaus-inspired removal of stale memories), and deduplication (write-time check against existing embeddings). The v1 schema already has the columns these need — `consolidated_into_id`, `consolidated_from_ids`, `confidence`, `last_accessed_at`, `access_count`, `memory_type` — so v1.5 is additive, not a restructure.

**v2 deferred (named, not built).** Failure-driven memory — the agent stores a procedural lesson when it gets corrected, so it doesn't repeat the mistake. Memory-injection security hardening following the Memory Injection Attacks paper ([arXiv 2503.03704](https://arxiv.org/abs/2503.03704)). Multi-tenant isolation via a `tenant_id` column and row-level security. Memory export/import. These are real features we want eventually; naming them here keeps them deliberate deferrals rather than accidental gaps.

## Status

Phase 1 architecture complete; Phase 2 scaffolding (directory tree, stub modules, SQL migration) is next. **No runtime code yet.** The single source of truth for design decisions is [`docs/architecture/iteration-log.md`](docs/architecture/iteration-log.md), which records what changed each iteration and why, plus the open concerns flagged for review.

## Using with your SDK

*TBD — produced in Phase 7 once v1 lands. Will show 5-line examples for OpenAI, Anthropic, and LangChain demonstrating Pattern A's SDK-agnostic interface — the same memory API, three different LLM calls.*

## Install / quickstart

*TBD — produced in Phase 7 once Docker compose + migrations land. Will require Postgres + pgvector + a Mistral API key (or a user-supplied embedder).*

## Future improvements

These are paths a user can take on top of MemorySQL that we deliberately don't build but actively support. Expanded continuously per plan Section 14 — when a v2-or-beyond idea surfaces during the build, it gets named here immediately rather than deferred to "polish."

- **LiteLLM as gateway.** Combine MemorySQL (memory operations, no LLM coupling) with [LiteLLM](https://github.com/BerriAI/litellm) (one OpenAI-compatible interface for 100+ providers) to get full provider freedom. We won't ship the integration; we'll document the recipe.
- **Embedder swap workflow.** Changing embedders mid-database invalidates existing embeddings (different model = different vector space). Picking an embedder is a per-database decision, not a runtime config flag — swapping is a migration, and we'll document the migration shape.

## Learnings

*Captured continuously through the build; populated as design choices and surprises accumulate. See plan Section 14 for the discipline — learnings are written as they happen, never deferred to the end.*

## Acknowledgements / inspiration

The design borrows shamelessly from the patterns the field has already settled on: LangChain's memory abstractions, LlamaIndex's retrieval composition, Letta's tiered self-editing memory, Mem0's operations-not-wrappers integration shape, and Zep's recency-weighted semantic search. MemorySQL is **not novel; correctly executed and well-tested** is the bar. The contribution is in the discipline — schema rigour, real-data tests, a clean Pattern A interface — not the ideas.
