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
