# Known Limitations — MemorySQL v1.5

Honest accounting of what doesn't work, what is deferred, and where the scale boundary is.

---

## Eviction

**Once-touched-forever rule.** `touch(memory_id)` sets `last_accessed_at = NOW()`. The v1 eviction filter is `WHERE last_accessed_at IS NULL`, so any memory touched even once is permanently shielded from eviction. This was a deliberate v1 simplification, flagged for Phase 6 review, and should be replaced in v2 with a time-decay rule (e.g. `last_accessed_at < NOW() - INTERVAL '90 days'`).

---

## Concurrency and state model

**Module-level singleton.** `memorysql.configure(dsn, embedder)` stores one connection and one embedder in module globals. Consequences:

- A second call to `configure()` silently replaces the previous connection without closing it — callers are responsible for cleanup.
- Concurrent threads sharing the same process share the same connection. psycopg3 connections are not thread-safe; callers must add locking or use one process per tenant.
- Not suitable for async frameworks (FastAPI, asyncio) without wrapping calls in `asyncio.to_thread()` or a similar thread-pool shim.

**No connection pooling.** One connection per `configure()` call. High-concurrency deployments need a pooler (pgBouncer, or a future v2 connection-factory interface).

---

## Consolidation

**O(m²) pairwise clustering.** `workers.consolidate(user_id)` compares every pair of episodic memories for the given user in Python. For a user with 500 memories that is ~125,000 dot products — fast enough for typical agent use but measurably slow beyond a few thousand memories per user. The operation is bounded per-user, not global, which contains the damage.

**Source episodics are not deleted.** After consolidation, source episodics are marked via `consolidated_into_id` but remain in `memories`. They accumulate until `workers.evict()` removes them. Before eviction runs, both the consolidated semantic memory and its three source episodics exist simultaneously. Callers who want immediate cleanup must call `evict()` after `consolidate()`.

**LLM verification only applies to clusters of size ≥ 3.** Pairs (size 2) are always consolidated regardless of whether `llm_verify` is supplied. This is intentional (pairs are low-risk) but may surprise callers who expect uniform verification behaviour.

---

## Workers (general)

**No scheduling.** Workers are plain callable functions — no cron, no LISTEN/NOTIFY, no message broker. Callers are responsible for invoking `consolidate`, `evict`, `summarize`, and `promote` from their own scheduler (systemd timer, cron, application logic). This is a deliberate design choice (iter 2 reversal); bundling a transport is listed as a v2 improvement.

**`summarize` and `promote` require a caller-supplied LLM.** There is no default or fallback implementation. Callers who do not provide the `llm` callable cannot use these workers.

---

## Embeddings

**Embedder swap invalidates all stored embeddings.** Every embedder uses a different vector space. Switching from `MistralEmbedder` to an OpenAI or sentence-transformers embedder means all existing `memories.embedding` values are incommensurable with new queries. A full re-embedding pass is required — MemorySQL does not provide migration tooling for this. Picking an embedder is a per-database decision, not a runtime flag.

**HNSW parameters are fixed at migration time.** The index is created with `m=16, ef_construction=64`. Tuning requires `REINDEX INDEX CONCURRENTLY`. The query-time recall parameter `ef_search` can be set per-session via `SET hnsw.ef_search = N` but is not exposed through the MemorySQL API.

---

## Scale boundary

This library is designed for single-process, portfolio-scale workloads. Rough estimates:

| Dimension | Practical ceiling | Bottleneck |
|---|---|---|
| Memories per deployment | ~10M rows | HNSW index build time; disk |
| Memories per user (consolidation) | ~5,000 | O(m²) Python clustering |
| Concurrent callers | 1 (per configure()) | Single connection, no pool |
| Query latency (HNSW, p99) | ~10ms | pgvector on commodity hardware |

For production multi-tenant workloads, consider: a connection pool (pgBouncer), per-request connection factory (v2 API), or a dedicated vector database for the embedding index.

---

## Not limitations — deliberate design choices

These are sometimes mistaken for limitations but are intentional:

- **No LLM SDK dependency** — Pattern A; users wire their own SDK. This is a feature, not a gap.
- **No auto-learning on retrieval** — v1 writes only on explicit `add_memory()` calls. Auto-promotion is a v1.5 feature via `workers.promote()`.
- **No built-in retry logic** — psycopg errors propagate as `MemorySQLError`. Retry/backoff is the caller's concern and depends on their deployment's failure model.
