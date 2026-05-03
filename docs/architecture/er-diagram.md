# MemorySQL — Entity-Relationship Diagram

> Iteration 2 — 2026-05-03. Tables and columns trace directly to `agent-memory-postgres-plan.md` Section 5; indexes trace to Section 6. Iter 2 changes are summarised in `iteration-log.md` § Iteration 2.
>
> Mermaid `erDiagram` is the primary artefact. Mermaid does not render index definitions, so a complementary **Index specification block** follows it — every index from Section 6 (plus the iter-2-added index on `deleted_memories.deleted_at`) is listed with type, columns, parameters, and a one-line justification.
>
> Every column from Section 5 is present and named identically. Iter 2 adds the `embedding_model` column to `memories` (and mirrored on `deleted_memories`) and a new `deleted_memories` audit table.

---

## 1. ER diagram

```mermaid
erDiagram
    SESSIONS ||--o{ MESSAGES : "has many"
    SESSIONS ||--o{ MEMORIES : "may originate (via promote(), v1.5)"
    MEMORIES ||--o{ MEMORIES : "consolidated_into (self-FK)"

    SESSIONS {
        UUID id PK
        UUID user_id "indexed via memories(user_id, memory_type) join scope"
        TIMESTAMPTZ started_at "default NOW()"
        TIMESTAMPTZ ended_at "NULL until memory.end_session(session_id) is called explicitly; v1 has no idle-timeout auto-detection (named as future improvement)"
        TEXT summary "NULL in v1; populated by v1.5 summarize(session_id)"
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
        memory_type_enum memory_type "semantic | episodic | procedural | other ('other' reserved for user-defined extensions; not used in v1)"
        VECTOR_1024 embedding "Mistral mistral-embed default; HNSW indexed"
        TEXT embedding_model "NOT NULL; e.g. 'mistral-embed', 'text-embedding-3-large'; populated by ingest service from the configured embedder; enables future re-embed migration script"
        TIMESTAMPTZ created_at "default NOW()"
        TIMESTAMPTZ last_accessed_at "NULL on insert (no DEFAULT); set ONLY by explicit memory.touch(memory_id) call. Eviction filter: WHERE last_accessed_at IS NULL AND created_at < NOW() - $interval. See iteration log: once-touched-forever implication carried into iter 3."
        INTEGER access_count "frequency signal; default 0"
        UUID consolidated_into_id FK "self-FK -> memories.id; NULL unless absorbed"
        UUID_ARRAY consolidated_from_ids "on consolidated rows, the source IDs; NULL otherwise"
        INTEGER confidence "count of supporting episodes; default 1, raised on consolidation"
    }

    DELETED_MEMORIES {
        UUID id PK "same UUID as the original memories.id (preserved on move)"
        UUID user_id "mirrored from memories"
        TEXT content "mirrored from memories"
        memory_type_enum memory_type "mirrored from memories"
        VECTOR_1024 embedding "mirrored from memories (kept for forensic / re-embed audits)"
        TEXT embedding_model "mirrored from memories"
        TIMESTAMPTZ created_at "mirrored from memories (original creation time)"
        TIMESTAMPTZ last_accessed_at "mirrored from memories at time of deletion (may be NULL)"
        INTEGER access_count "mirrored from memories"
        UUID consolidated_into_id "mirrored from memories (no FK; parent may also be in this table)"
        UUID_ARRAY consolidated_from_ids "mirrored from memories"
        INTEGER confidence "mirrored from memories"
        TIMESTAMPTZ deleted_at "NOT NULL DEFAULT NOW(); when the move-on-delete happened"
        TEXT deletion_reason "NOT NULL; values: 'eviction' | 'user_request' | 'consolidation_cleanup' | (free-form for v2)"
    }
```

### Notes on the diagram

- Mermaid does not natively support the `vector(1024)` type or `UUID[]` arrays in `erDiagram` syntax — those columns are rendered as `VECTOR_1024` and `UUID_ARRAY` for diagram readability. The actual SQL types used in the Phase 2 migration are `vector(1024)` and `UUID[]`. This is a notational compromise, not a schema deviation.
- `memory_type_enum` is a Postgres enum: `CREATE TYPE memory_type_enum AS ENUM ('semantic', 'episodic', 'procedural', 'other');`. The `'other'` value is **reserved for user-defined extensions** — it lets users tag a memory outside the three Tulving types without a schema migration. **Not used by any v1 code path** (no demo, no test, no internal write picks `'other'`); it exists purely as a forward-compatibility escape hatch.
- The self-FK `consolidated_into_id -> memories.id` is `ON DELETE SET NULL` (if a parent is evicted, children become independent rows again rather than dangling). Documented as a deliberate choice in the iteration log.
- `consolidated_from_ids UUID[]` is **not** a normalised foreign-key relationship (Postgres array of UUIDs has no per-element FK constraint). This is a deliberate denormalisation for read performance — fetching a consolidated memory's sources is a single row read instead of a join. The Phase 2.5 reviewer will scrutinise this; the rationale is recorded here so the rebuttal is ready.
- **`embedding_model TEXT NOT NULL`** (iter 2 addition) is populated automatically by the ingest service from the configured `Embedder.name`. It records *which* model produced the vector. A future "re-embed migration script" (named in the iteration log as a future improvement) will detect rows where the configured embedder no longer matches the stored model and offer to re-embed. Mirrored on `deleted_memories` so audits remain meaningful after eviction.
- `deleted_memories` is intentionally drawn **without** a relationship arrow to `memories`: a memory exists in exactly one of the two tables at any time, and the move is non-reversible. There is no foreign key between them (the original `id` is preserved on move so cross-table forensics remain possible without a constraint that would require both rows to coexist).
- **`deleted_memories`** (iter 2 addition) is the audit-table eviction target. When `evict()` (or any other deletion path) removes a memory, the row is *moved* — `INSERT INTO deleted_memories ... ; DELETE FROM memories ...` in a single transaction. The main `memories` table stays clean (no `WHERE deleted IS NULL` filter on every retrieval), and operational visibility into what got pruned is preserved. `deletion_reason` distinguishes eviction from user-requested deletes from consolidation cleanup.
- **`last_accessed_at`** semantics are tightened in iter 2: `TIMESTAMPTZ NULL` (no `DEFAULT NOW()`). It stays NULL until `memory.touch(memory_id)` is called explicitly. Eviction filters `WHERE last_accessed_at IS NULL AND created_at < NOW() - $interval`. Implication carried into iter 3 / Phase 6: a memory that has been touched even once will *never* be evicted under this rule. The user accepted this on iter 2 review; named in the iteration log so future readers reconsider if real usage shows it is too lenient.

---

## 2. Index specification — every index from Section 6 with one-line justification

| # | Index | Table | Column(s) | Type | Parameters | Justification |
|---|---|---|---|---|---|---|
| 1 | `idx_memories_embedding_hnsw` | `memories` | `embedding` | HNSW | `vector_cosine_ops`, `m=16`, `ef_construction=64` | Semantic + hybrid retrieval. **`m=16`**: pgvector default; controls graph connectivity per node — high enough for good recall on millions of vectors, low enough that build time and index size stay reasonable for portfolio scale. **`ef_construction=64`**: pgvector default; controls candidate list size during build — higher = better recall but slower build. 64 is the documented sweet spot for the low-millions vector range we target. **`vector_cosine_ops`**: Mistral embeddings are L2-normalised, so cosine distance is the canonical similarity metric and the one used by the over-fetch + re-rank query in §7 of the plan. |
| 2 | `idx_messages_session_created` | `messages` | `(session_id, created_at DESC)` | B-tree | composite | Recency retrieval — "last N messages from session X" is the primary read pattern, and a composite index with `created_at DESC` matches the `ORDER BY created_at DESC LIMIT N` query without a sort step. Verified by `EXPLAIN ANALYZE` in Phase 6. |
| 3 | `idx_memories_last_accessed` | `memories` | `last_accessed_at` | B-tree | single column | Eviction batch (v1.5) scans `WHERE last_accessed_at IS NULL AND created_at < NOW() - $interval` — index supports the NULL-and-old probe; eviction sweep is global, not user-scoped. |
| 4 | `idx_memories_user_type` | `memories` | `(user_id, memory_type)` | B-tree | composite | Filtered retrieval ("only this user's procedural memories") and consolidation candidate fetch ("all this user's episodics for clustering"). Composite ordering (`user_id` first) matches the `WHERE user_id = $1 AND memory_type = $2` access pattern; lookups by `user_id` alone still use the leftmost prefix. |
| 5 | `idx_deleted_memories_deleted_at` | `deleted_memories` | `deleted_at` | B-tree | single column | **(Iter 2 addition.)** Retention sweeps (`DELETE FROM deleted_memories WHERE deleted_at < NOW() - $retention`) and audit queries (`how many memories were evicted last week?`) both range-scan on `deleted_at`. Single-column ascending B-tree gives `O(log n + matched)` for either. |

### Additional implicit indexes

These are created automatically by Postgres for the constraints below; mentioned for completeness so the Phase 2.5 reviewer has the full picture:

- `pkey` on each table's `id` (primary key, B-tree, unique).
- `messages.session_id` is covered by index 2's leading column.
- `memories.consolidated_into_id` — **explicit secondary B-tree** added so that "find all memories absorbed into X" is fast for Demo 2 Act 3's storage-state SELECT. One-line justification: small index, supports the demo's verification query and any future "show me where this memory came from" UX.
- `deleted_memories` does **not** mirror the HNSW index from `memories`. We do not perform vector search across deleted rows in v1; if a future audit feature needs it, the index can be added as an additive migration.

---

## 3. Constraints and FK behaviour

| Constraint | Definition | Reason |
|---|---|---|
| `messages.session_id` FK | `REFERENCES sessions(id) ON DELETE CASCADE` | A deleted session implies its messages are gone; safe because sessions are write-once-then-readonly after `ended_at`. |
| `memories.consolidated_into_id` FK | `REFERENCES memories(id) ON DELETE SET NULL` | Eviction (v1.5) may delete a consolidated parent before its sources expire; we want sources to survive as independent rows, not cascade-die. |
| `memories.confidence` | `CHECK (confidence >= 1)` | A memory always supports at least itself; consolidated memories raise this. |
| `memories.access_count` | `DEFAULT 0`, `CHECK (access_count >= 0)` | Frequency counter is monotonically non-decreasing. |
| `memories.memory_type` | `NOT NULL` (enum) | Every memory has a type; `'other'` is the reserved escape hatch (not used in v1). |
| `memories.embedding_model` | `NOT NULL` | Every memory must record which model produced its vector — non-negotiable for the future re-embed migration to be possible. |
| `messages.role` | `CHECK (role IN ('user', 'assistant', 'system', 'tool'))` | Restrict to the four canonical chat roles; documents intent at the schema level. |
| `deleted_memories.deletion_reason` | `NOT NULL` | Every audit row must say *why* it was deleted; enables retention policy tuning and operational reporting. |
| `deleted_memories.deleted_at` | `NOT NULL DEFAULT NOW()` | Audit timestamp set on the move; never updated. |

---

## 4. Trace from ER to component diagram (mutual consistency check)

Every entity in this ER traces to a component in `component-diagram.md`, and every component that touches storage traces to an entity here.

| ER entity | Components that read it | Components that write it |
|---|---|---|
| `sessions` | Recency retriever (joins for context), `summarize()` (v1.5), `promote()` (v1.5) | Ingest service, `summarize()` (`summary` column), `memory.end_session()` (`ended_at`) |
| `messages` | Recency retriever, `summarize()` (v1.5), `promote()` (v1.5) | Ingest service |
| `memories` | Semantic retriever, Hybrid retriever, `consolidate()` (v1.5), `evict()` (v1.5), `dedupe_check()` (v1.5), `memory.touch()` (writes `last_accessed_at` only) | Ingest service (writes from user via `add_memory`, stamps `embedding_model`), `consolidate()` (writes new semantic rows + updates `consolidated_into_id`), `promote()` (writes from session-end extraction) |
| `deleted_memories` | (no v1 read path; read by future retention sweeps and audit queries) | `evict()` (writes audit row + deletes from `memories` in one transaction); any other deletion path uses the same move-then-delete pattern |

No orphan tables. No components writing to a table not listed here.

---

## 5. v1.5 / v2 column accommodation — explicit verification

The plan's Phase 1 success criteria require that v1.5 features are accommodated by the schema **without future restructuring**. Per-feature mapping (updated for iter 2):

| v1.5 feature | Columns / tables it uses | Schema change required at v1.5 turn-on? |
|---|---|---|
| `promote()` | (no new columns; just writes new `memories` rows) | No |
| `consolidate()` | `memory_type`, `consolidated_into_id`, `consolidated_from_ids`, `confidence` | No — all four already in v1 schema |
| `summarize()` | `sessions.summary`, `sessions.ended_at` | No |
| `evict()` | `last_accessed_at`, `created_at`, `deleted_memories` (move target) | No — `deleted_memories` ships in v1 schema for this reason |
| `dedupe_check()` | `embedding` (reuses HNSW index) | No |

| v2 feature (Section 15) | Schema delta | Restructure required? |
|---|---|---|
| Failure-driven memory | (uses `memory_type='procedural'`; no new columns required) | No |
| Multi-tenant isolation | Add `tenant_id UUID NOT NULL` to all four tables (`sessions`, `messages`, `memories`, `deleted_memories`); extend index 4 to `(tenant_id, user_id, memory_type)`; add row-level security policies | Additive — new column + new policies, no existing column or index dropped |
| Memory export/import | (no schema change; new public-API surface only) | No |
| Re-embed migration script | (uses `embedding_model` column already in v1 schema) | No — column shipped in v1 specifically to make this v2 utility possible without a migration |

Conclusion: every v1.5 column is in v1; every v2 feature is additive. The iteration log records this as the architectural-debt check.
