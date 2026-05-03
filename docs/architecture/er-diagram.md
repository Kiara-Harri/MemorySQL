# MemorySQL — Entity-Relationship Diagram

> Iteration 1 — 2026-05-03. Tables and columns trace directly to `agent-memory-postgres-plan.md` Section 5; indexes trace to Section 6.
>
> Mermaid `erDiagram` is the primary artefact. Mermaid does not render index definitions, so a complementary **Index specification block** follows it — every index from Section 6 is listed with type, columns, parameters, and a one-line justification.
>
> Every column from Section 5 is present and named identically.

---

## 1. ER diagram

```mermaid
erDiagram
    SESSIONS ||--o{ MESSAGES : "has many"
    SESSIONS ||--o{ MEMORIES : "may originate (via promotion, v1.5)"
    MEMORIES ||--o{ MEMORIES : "consolidated_into (self-FK)"

    SESSIONS {
        UUID id PK
        UUID user_id "indexed via memories(user_id, memory_type) join scope"
        TIMESTAMPTZ started_at "default NOW()"
        TIMESTAMPTZ ended_at "NULL until session closes; triggers v1.5 promotion + summarisation"
        TEXT summary "NULL in v1; populated by v1.5 summarisation worker"
    }

    MESSAGES {
        UUID id PK
        UUID session_id FK "-> sessions.id, ON DELETE CASCADE"
        TEXT role "user | assistant | system | tool"
        TEXT content "raw message text, no truncation"
        TIMESTAMPTZ created_at "default NOW(); indexed for recency"
    }

    MEMORIES {
        UUID id PK
        UUID user_id "scope key — memories outlive sessions"
        TEXT content "the fact / event / procedure as a string"
        memory_type_enum memory_type "semantic | episodic | procedural | other"
        VECTOR_1024 embedding "Mistral mistral-embed default; HNSW indexed"
        TIMESTAMPTZ created_at "default NOW()"
        TIMESTAMPTZ last_accessed_at "EVICTION-ONLY signal; NOT updated on retrieval"
        INTEGER access_count "frequency signal for eviction; default 0"
        UUID consolidated_into_id FK "self-FK -> memories.id; NULL unless absorbed"
        UUID_ARRAY consolidated_from_ids "on consolidated rows, the source IDs; NULL otherwise"
        INTEGER confidence "count of supporting episodes; default 1, raised on consolidation"
    }
```

### Notes on the diagram

- Mermaid does not natively support the `vector(1024)` type or `UUID[]` arrays in `erDiagram` syntax — those columns are rendered as `VECTOR_1024` and `UUID_ARRAY` for diagram readability. The actual SQL types used in the Phase 2 migration are `vector(1024)` and `UUID[]`. This is a notational compromise, not a schema deviation.
- `memory_type_enum` is a Postgres enum: `CREATE TYPE memory_type_enum AS ENUM ('semantic', 'episodic', 'procedural', 'other');`.
- The self-FK `consolidated_into_id -> memories.id` is `ON DELETE SET NULL` (if a parent is evicted, children become independent rows again rather than dangling). Documented as a deliberate choice in the iteration log.
- `consolidated_from_ids UUID[]` is **not** a normalised foreign-key relationship (Postgres array of UUIDs has no per-element FK constraint). This is a deliberate denormalisation for read performance — fetching a consolidated memory's sources is a single row read instead of a join. The Phase 2.5 reviewer will scrutinise this; the rationale is recorded here so the rebuttal is ready.

---

## 2. Index specification — every index from Section 6 with one-line justification

| # | Index | Table | Column(s) | Type | Parameters | Justification |
|---|---|---|---|---|---|---|
| 1 | `idx_memories_embedding_hnsw` | `memories` | `embedding` | HNSW | `vector_cosine_ops`, `m=16`, `ef_construction=64` | Semantic + hybrid retrieval. **`m=16`**: pgvector default; controls graph connectivity per node — high enough for good recall on millions of vectors, low enough that build time and index size stay reasonable for portfolio scale. **`ef_construction=64`**: pgvector default; controls candidate list size during build — higher = better recall but slower build. 64 is the documented sweet spot for the low-millions vector range we target. **`vector_cosine_ops`**: Mistral embeddings are L2-normalised, so cosine distance is the canonical similarity metric and the one used by the over-fetch + re-rank query in §7 of the plan. |
| 2 | `idx_messages_session_created` | `messages` | `(session_id, created_at DESC)` | B-tree | composite | Recency retrieval — "last N messages from session X" is the primary read pattern, and a composite index with `created_at DESC` matches the `ORDER BY created_at DESC LIMIT N` query without a sort step. Verified by `EXPLAIN ANALYZE` in Phase 6. |
| 3 | `idx_memories_last_accessed` | `memories` | `last_accessed_at` | B-tree | single column | Eviction batch job (v1.5) scans `WHERE last_accessed_at < NOW() - $interval` — a single-column ascending B-tree gives `O(log n + deleted)` scan. Standalone (not composite) because the eviction sweep is global, not user-scoped. |
| 4 | `idx_memories_user_type` | `memories` | `(user_id, memory_type)` | B-tree | composite | Filtered retrieval ("only this user's procedural memories") and consolidation candidate fetch ("all this user's episodics for clustering"). Composite ordering (`user_id` first) matches the `WHERE user_id = $1 AND memory_type = $2` access pattern; lookups by `user_id` alone still use the leftmost prefix. |

### Additional implicit indexes

These are created automatically by Postgres for the constraints below; mentioned for completeness so the Phase 2.5 reviewer has the full picture:

- `pkey` on each table's `id` (primary key, B-tree, unique).
- `messages.session_id` is covered by index 2's leading column.
- `memories.consolidated_into_id` — **explicit secondary B-tree** added so that "find all memories absorbed into X" is fast for Demo 2 Act 3's storage-state SELECT. One-line justification: small index, supports the demo's verification query and any future "show me where this memory came from" UX.

---

## 3. Constraints and FK behaviour

| Constraint | Definition | Reason |
|---|---|---|
| `messages.session_id` FK | `REFERENCES sessions(id) ON DELETE CASCADE` | A deleted session implies its messages are gone; safe because sessions are write-once-then-readonly after `ended_at`. |
| `memories.consolidated_into_id` FK | `REFERENCES memories(id) ON DELETE SET NULL` | Eviction (v1.5) may delete a consolidated parent before its sources expire; we want sources to survive as independent rows, not cascade-die. |
| `memories.confidence` | `CHECK (confidence >= 1)` | A memory always supports at least itself; consolidated memories raise this. |
| `memories.access_count` | `DEFAULT 0`, `CHECK (access_count >= 0)` | Frequency counter is monotonically non-decreasing. |
| `memories.memory_type` | `NOT NULL` (enum) | Every memory has a type; `'other'` is the escape hatch. |
| `messages.role` | `CHECK (role IN ('user', 'assistant', 'system', 'tool'))` | Restrict to the four canonical chat roles; documents intent at the schema level. |

---

## 4. Trace from ER to component diagram (mutual consistency check)

Every entity in this ER traces to a component in `component-diagram.md`, and every component that touches storage traces to an entity here.

| ER entity | Components that read it | Components that write it |
|---|---|---|
| `sessions` | Recency retriever (joins for context), Summarisation worker (v1.5), Promotion worker (v1.5) | Ingest service, Summarisation worker (`summary` column), session lifecycle hooks (`ended_at`) |
| `messages` | Recency retriever, Summarisation worker (v1.5), Promotion worker (v1.5) | Ingest service |
| `memories` | Semantic retriever, Hybrid retriever, Consolidation worker (v1.5), Eviction worker (v1.5), Deduplication checker (v1.5) | Ingest service (writes from user via `add_memory`), Consolidation worker (writes new semantic rows + updates `consolidated_into_id`), Promotion worker (writes from session-end extraction) |

No orphan tables. No components writing to a table not listed here.

---

## 5. v1.5 / v2 column accommodation — explicit verification

The plan's Phase 1 success criteria require that v1.5 features are accommodated by the schema **without future restructuring**. Per-feature mapping:

| v1.5 feature | Columns it uses | Schema change required at v1.5 turn-on? |
|---|---|---|
| Promotion | (no new columns; just writes new `memories` rows) | No |
| Consolidation | `memory_type`, `consolidated_into_id`, `consolidated_from_ids`, `confidence` | No — all four already in v1 schema |
| Summarisation | `sessions.summary`, `sessions.ended_at` | No |
| Eviction | `last_accessed_at`, `access_count` | No |
| Deduplication | `embedding` (reuses HNSW index) | No |

| v2 feature (Section 15) | Schema delta | Restructure required? |
|---|---|---|
| Failure-driven memory | (uses `memory_type='procedural'`; no new columns required) | No |
| Multi-tenant isolation | Add `tenant_id UUID NOT NULL` to all three tables; extend index 4 to `(tenant_id, user_id, memory_type)`; add row-level security policies | Additive — new column + new policies, no existing column or index dropped |
| Memory export/import | (no schema change; new public-API surface only) | No |

Conclusion: every v1.5 column is in v1; every v2 feature is additive. The iteration log records this as the architectural-debt check.
