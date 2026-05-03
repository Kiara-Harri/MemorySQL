# Architecture Iteration Log

> Per `agent-memory-postgres-plan.md` §8 Phase 1, max 5 iterations. Convergence requires explicit user approval.

---

## Iteration 1 — 2026-05-03

### What changed and why

Initial design. Two artefacts produced:

- `docs/architecture/component-diagram.md` — three Mermaid diagrams (v1 core, v1.5 extensions, coordinator + separate Postgres). The split is deliberate: a single diagram with all v1 + v1.5 + coordinator components on one canvas was tried mentally and produced an unreadable arrow tangle. Splitting along the v1 / v1.5 / coordinator-infra axis matches how a reader would learn the system: ship v1, layer v1.5, recognise the coordinator as separate infra.
- `docs/architecture/er-diagram.md` — Mermaid `erDiagram` with all three tables and every Section 5 column, plus a complementary index spec block (Mermaid does not render indexes natively) and an explicit v1.5 / v2 column-accommodation table.

The two artefacts are mutually consistent — every entity in the ER is touched by a component in the architecture, and every component that touches storage maps to an entity. A trace table is included in §4 of `er-diagram.md`.

### Design decisions made beyond the plan's literal specification

These are judgement calls I had to make because the plan didn't fully specify them. Each is recorded so iter 2 can challenge them.

- **Coordinator's separate Postgres = second database in the same Docker compose stack, single Postgres container.** Section 13 Decision 1 said "separate Postgres instance (separate database/schema, same Docker compose stack)" — I picked **two databases in one container** over **two schemas in one database** and over **two separate containers**. Rationale: two databases give full namespace isolation (no `search_path` accidents) without the operational ceremony of a second container. The `docker-compose.yml` in Phase 2 will run one Postgres service with init SQL creating `memorysql_app` and `memorysql_coordinator`. Recorded in `component-diagram.md` §3.

- **Communicator is a role, not an architectural component.** Section 13 Decision 2 was already explicit on this — recording it here so subsequent phases (and the Phase 2.5 reviewer) don't ask whether the Communicator needs a box on the diagram. It does not. It is a system-prompt persona spawned during Phase 4 and again as a release gate before Phase 6 sign-off.

- **Worker → DB communication = Postgres `LISTEN`/`NOTIFY` + scheduled cron, no message broker.** The plan says workers run async/batch; it does not mandate a transport. I chose `LISTEN`/`NOTIFY` + cron for v1.5 because we are single-instance, low-scale, and adding Redis/Celery is unjustified ceremony for a portfolio system. Documented in `component-diagram.md` §2.

- **Embedder `lru_cache` placement.** The plan mentions `lru_cache` for tests; I placed it as a wrapper *inside* the embedder boundary, below the Protocol implementations, so production hot paths benefit from it too (repeated retrievals of the same query string). This is a small but explicit choice — the cache is per-process, not shared across workers. If iter 2 wants a shared cache (Redis, Postgres-backed), that's a separate decision.

- **Deduplication is in-process, not a separate worker.** Plan §2 lists deduplication as a v1.5 management feature. It's the only one that *must* run synchronously (write-time pre-insert check). I represented it as a hook on the ingest path, not as a background worker, even though the plan groups it with the other four. Recorded so iter 2 knows it's a deliberate categorisation.

- **`consolidated_from_ids UUID[]` deliberately denormalised.** A Postgres array can't carry per-element FK constraints. The normalised alternative (a join table `memory_sources(consolidated_id, source_id)`) was considered and rejected for v1.5 read performance — fetching a consolidated memory's sources should be a single row read for Demo 2 Act 3. Phase 2.5 reviewer will challenge this; the rationale is recorded in `er-diagram.md` §1 and ready for rebuttal.

- **`consolidated_into_id` FK uses `ON DELETE SET NULL`, not `CASCADE`.** When a consolidated parent is eventually evicted, its sources should survive as independent rows rather than cascade-die. Plan does not specify; I chose the eviction-friendly behaviour. Recorded in `er-diagram.md` §3.

- **Explicit secondary B-tree on `memories.consolidated_into_id`.** Not in Section 6's enumerated list, but added because Demo 2 Act 3's verification query (`SELECT * FROM memories WHERE consolidated_into_id = $1`) needs it. Small index, named justification.

- **`messages.role` is a `CHECK` constraint, not an enum.** The four roles (user/assistant/system/tool) are unlikely to expand; a `CHECK IN (...)` is simpler than a Postgres enum and cheaper to extend if needed. Plan does not specify.

- **v2 slot-in points named explicitly on the diagram.** Plan §15 lists v2 features but doesn't require them on the architecture diagram. I added a deferred "v2 slot-in points" subgraph to the v1.5 diagram with three boxes (failure-driven memory, multi-tenant, export/import) and arrows showing where each one would attach. This makes the success criterion "design accommodates v2 deferred features without requiring later restructuring" *visible*, not just asserted.

### Open concerns / design gaps for the user to resolve in iter 2

In rough priority order — most likely to materially change the design first.

1. **Coordinator memory hygiene boundary.** The coordinator writes things like "agent X handles SQL faster than agent Y" into its own Postgres. Where do those memories live structurally — is the coordinator's `memories` table identical to the application's, or does it need a different `memory_type` set (e.g., `agent_performance`, `blocker`, `decision_rationale`)? My current diagram shows the coordinator using the **same library and same schema**, which is the strongest dogfooding signal but may force the application schema to host coordinator-specific concerns. Iter 2 should resolve.

2. **Embedder cache shape and scope.** Per-process `lru_cache` is fine for v1 single-process and for tests. If Phase 4 ends up running multiple workers (consolidation worker, eviction worker as separate processes), each one re-hits the embedding API. Worth raising now: do we want a Postgres-backed embedding cache table (`embedding_cache(text_hash, embedding, dim, model)`) so all workers and the application share cache state? It's cheap, additive, and resolves a real cost concern. Out of scope for v1; flagged for iter 2 to decide whether to design the slot-in.

3. **Workers' invocation surface.** I chose `LISTEN`/`NOTIFY` + cron with no broker. But Phase 4 has to run *something* to be the listener — is that the coordinator agent? A standalone Python process? A `pg_cron` scheduled job inside Postgres itself? Each has trade-offs (debuggability vs ceremony vs operational simplicity). Left unspecified in v1; iter 2 should pin it for v1.5.

4. **Hybrid retrieval weights surface.** The plan's example query hardcodes `0.7 * distance + 0.3 * recency`. Are these weights exposed as parameters on `retrieve(mode='hybrid', semantic_weight=0.7, recency_weight=0.3)`, or are they config-only, or fixed? This is a public-API decision that touches Phase 3 (signature locking). Flagged so it doesn't get decided silently.

5. **Whether `last_accessed_at` is *ever* updated.** The plan is firm that retrieval does not update it (correctly — write contention + feedback loop). But something must, or it's just `created_at` under another name. Candidates: explicit user "this was useful" feedback, consolidation runs (touches sources before linking), or only the eviction worker (writes a "marked for review" pseudo-touch). Not specified. Affects whether the column is meaningful at all.

6. **Soft-delete vs hard-delete for eviction.** Plan §12 says consolidated sources are "marked, not deleted — deletion is eviction's concern." But eviction itself: is it a hard `DELETE` or a soft tombstone (`deleted_at` column, filtered out at retrieval time)? Soft-delete makes "undo" possible and audit trails meaningful; hard-delete keeps the table small. Not specified. Affects index 3's selectivity and the `memories` row count over time.

7. **Multi-instance / horizontal scaling story.** Plan implicitly assumes single-instance Postgres (HNSW index is in-memory per connection in pgvector). If iter 2 wants to flag multi-instance as a design constraint (read replicas? logical replication for the coordinator's DB?), now is the time. Currently scoped out.

8. **Session lifecycle ownership.** Who calls "session ended" — the user (explicit `memory.end_session(session_id)`), an idle timeout worker, or both? Affects whether `sessions.ended_at` is populated reliably enough for promotion/summarisation to fire. Plan does not specify the surface.

9. **`memory_type='other'` semantics.** The enum has an escape hatch for memories that don't fit the three Tulving types. Is this for forward compatibility (so the enum can survive future v2 types without a migration), or is it a real category for memories the agent doesn't know how to classify? Documenting either way prevents drift.

10. **Embedder swap migration tooling.** Plan §4 acknowledges that swapping embedders invalidates existing embeddings and is "a migration, not a setting change." Iter 2 might want to specify whether we *ship* a re-embed migration script (read all memories, embed with new model, write back) or just document the requirement and leave it to the user. Affects whether the design needs a "model" column on `memories.embedding` to detect mismatches.

### Convergence status

Iteration 1 of 5. Awaiting user review.

---

## Iteration 2 — 2026-05-03

### What changed and why

The user reviewed iter 1 and resolved all 10 open concerns. Several resolutions reverse iter 1 choices; iter 2 replaces them rather than preserving the old design for its own sake. In summary:

1. **Coordinator memory backend** moves from a separate Postgres instance to a single `coordinator/scratchpad.md` file. The chicken-and-egg dependency (the coordinator runs *during the build* of MemorySQL, so it cannot dogfood a library that doesn't exist yet) made the iter 1 design unworkable. Plan §13 Decision 1 was edited to reflect this; the iter 1 "two databases in one container" diagram is removed.
2. **Embedder cache** is removed from the production embedder boundary and confined to the test layer (which the plan §4 already specified). Production embedder calls are not cached.
3. **Workers become plain callable functions** (`consolidate(user_id)`, `evict()`, `summarize(session_id)`, `dedupe_check(content, user_id)`, `promote(session_id)`). The iter 1 LISTEN/NOTIFY + cron transport is removed. Auto-scheduling is named as a future improvement.
4. **Hybrid retrieval weights** are exposed as public parameters on `retrieve()` with documented defaults `semantic_weight=0.7`, `recency_weight=0.3`.
5. **`last_accessed_at` is `TIMESTAMPTZ NULL`** (no default), set only by an explicit `memory.touch(memory_id)` call. Eviction filter becomes `WHERE last_accessed_at IS NULL AND created_at < NOW() - $interval`.
6. **Eviction moves rows to `deleted_memories`** (audit table) instead of hard-deleting. Same columns plus `deleted_at` and `deletion_reason`.
7. **Single Postgres database** (combined with #1): one DB hosting `sessions`, `messages`, `memories`, `deleted_memories`. The two-database/two-schema/two-container comparison is dropped.
8. **`memory.end_session(session_id)`** is added to the public API surface as the explicit lifecycle hook. No idle-timeout auto-detection in v1.
9. **`memory_type='other'`** is documented as reserved for user-defined extensions; not used by any v1 code path.
10. **`embedding_model TEXT NOT NULL`** column added to `memories` (and mirrored on `deleted_memories`). Populated automatically by the ingest service from the configured embedder. Enables a future re-embed migration script (named as future improvement, not built in v1).

### Design decisions reversed from iter 1

- **Coordinator on Postgres → coordinator on `scratchpad.md`.** Reason: chicken-and-egg dependency. The coordinator runs during the build of the library it would otherwise dogfood. The iter 1 narrative of "eats own dogfood" was strong but technically impossible. Replacement is a plain-text file the coordinator and build agents read/write directly; no infrastructure dependency.
- **Embedder `lru_cache` at production layer → cache at test layer only.** Reason: production embedder calls do not repeat (real user input is unique). The cache was solving a test-only problem; placing it in production was speculative optimisation. Plan §4 already specified the test-layer location; iter 1 inadvertently promoted it.
- **LISTEN/NOTIFY + cron worker invocation → plain function workers.** Reason: scheduling is a deployment concern, not a v1.5 capability. Exposing the workers as ordinary callable functions keeps the v1.5 surface honest and lets users (or a future scheduler we haven't built) trigger them however they like.

### Other iter 2 changes from open concerns

- **Tunable hybrid weights** moved from "implicit constants" to public `retrieve()` parameters with documented defaults. Affects Phase 3 signature locking — recorded here so the Phase 3 author cannot miss them.
- **`deleted_memories` audit table** added to the ER diagram with full column set, `deleted_at` B-tree index, and trace-table entry. The mutual-consistency table now lists `deleted_memories` with `evict()` as its writer and (none) as its v1 reader; this matches the architectural intent that the audit table exists for retention sweeps and operational visibility, not for live retrieval.
- **`embedding_model` column** added to both `memories` and `deleted_memories`, with `NOT NULL` constraint. The Embedder Protocol gains a `name` attribute that the ingest service stamps onto every new row.

### New learnings (per-resolution headlines, README "Learnings" style)

**Chicken-and-egg dependency check.** The coordinator can't dogfood a library that doesn't exist yet. We missed it in iter 1 because "eats own dogfood" felt like a strong narrative beat; the user caught it by asking the obvious question — "what does the coordinator use *before* the library is built?" — and the entire iter 1 coordinator-Postgres design collapsed in one breath. The lesson is to walk the temporal path of every component, not just the topology: when does this exist, when does it run, what does it depend on at *that* moment? Strong narratives are not a substitute for the dependency check.

**Speculative caching adds complexity without benefit.** Production embedder calls don't repeat — real user input is unique by construction. The iter 1 `lru_cache` inside the embedder boundary was solving a test-only problem (test suites do hit the same fixture strings repeatedly) and dressing it as a production concern. Putting it in production cost us nothing concrete, but it polluted the boundary diagram with a cache box that did no work. The lesson: caches need a named hot path. If you can't point to the workload that benefits, the cache belongs at whatever layer the workload actually exists — in our case, the test fixture.

**Audit-table eviction beats both hard-delete and soft-delete.** Hard-delete loses operational visibility — once a memory is gone, you can't tell whether it was evicted, mistakenly removed by the user, or scrubbed by consolidation cleanup. Soft-delete (a `deleted` flag on `memories`) preserves visibility but forces every retrieval query to filter `WHERE deleted IS NULL`, polluting hot paths and risking accidental leaks. Moving rows to `deleted_memories` in a transaction gives you the clean main table *and* the audit trail. The cost is one extra table and a `move` instead of a `delete`; the benefit is a retention sweep that's a single `DELETE FROM deleted_memories WHERE deleted_at < $threshold` and a "what got pruned last week?" query that's a one-line range scan.

**Scheduling is a deployment concern, not a capability.** Iter 1 wrapped the v1.5 workers with a transport (LISTEN/NOTIFY) and a scheduler (cron) on the theory that a memory *system* needs autonomous workers. Iter 2 stripped both out: the workers are now plain callable functions (`consolidate / evict / summarize / dedupe_check / promote`), and *when they run* is left to the user. The capability and the cadence are separable concerns — bundling them inflates v1.5 scope (we now own a scheduler we never wanted to own) and locks users into our deployment opinions (one `docker compose up`, one Postgres connection, one transport choice). Pulling them apart kept v1.5 honest and made the auto-scheduling we *might* one day build a clean, opt-in future improvement rather than a load-bearing iter-1 assumption.

### Future improvements named in iter 2

These were surfaced by the iter 2 resolutions and do not belong in v1.5. Each is a deliberate deferral, not an accidental gap. They will appear in the README's "Future improvements" section per plan §14.

- **Auto-detect idle session timeout.** v1 requires explicit `memory.end_session(session_id)` to populate `sessions.ended_at`. A future improvement is a configurable idle detector (e.g. "session ends if no message for N minutes") that fires `end_session` automatically. Affects which sessions get auto-summarised and auto-promoted.
- **Auto-schedule for v1.5 functions.** v1.5 ships `consolidate / evict / summarize / dedupe_check / promote` as plain functions with no scheduler. A future improvement is a built-in scheduler (cron / pg_cron / a small scheduling daemon) that calls them on a configurable cadence. Optional — users may prefer to wire their own scheduling.
- **Re-embed migration script.** A utility shipped with the package that detects mismatches between the configured embedder and stored `embedding_model`, optionally re-embeds existing memories with the new model, and treats the operation with full resync semantics (transactional, resumable, dry-runnable). Made *possible* by the v1 `embedding_model` column; not built in v1.

### Open concern carried into iter 3 / Phase 6

- **`last_accessed_at` once-touched-forever rule.** Under the iter 2 eviction filter (`last_accessed_at IS NULL AND created_at < NOW() - $interval`), a memory that has been touched even once will *never* be evicted — its field is no longer NULL. The user accepted this on iter 2 review with the literal interpretation in place. Named here so a future reviewer (iter 3 reviewer or Phase 6 test author) reconsiders if real usage shows it is too lenient. Candidate refinements if needed: tier the filter (`last_accessed_at IS NULL OR last_accessed_at < NOW() - $longer_interval`), or pair `touch` with a TTL, or make `touch` set a separate `last_touched_at` column and keep `last_accessed_at` for system-driven updates only.

### Convergence status

Iteration 2 of 5. Awaiting user review.
