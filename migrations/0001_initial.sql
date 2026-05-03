-- MemorySQL — initial migration (0001).
--
-- Source of truth:
--   docs/architecture/er-diagram.md  (entities, columns, constraints, indexes)
--   docs/architecture/component-diagram.md  (which component reads/writes which table)
--   agent-memory-postgres-plan.md  Sections 5 (schema) and 6 (indexes)
--
-- Runnable end-to-end against an empty `memorysql` database with the
-- `vector` and `pgcrypto` extensions installed (see docker/init/01_extensions.sql).
-- Apply with:
--   psql -U memorysql -d memorysql -f migrations/0001_initial.sql
--
-- Wrapped in a single transaction so a failure leaves the database
-- untouched. Postgres allows `CREATE TYPE` and `CREATE TABLE` inside a
-- transaction.

BEGIN;

-- ---------------------------------------------------------------------------
-- 1. Enum: memory_type
-- ---------------------------------------------------------------------------
-- Three Tulving categories (semantic / episodic / procedural) plus 'other'
-- as a forward-compatibility escape hatch (per iter 2 resolution #9 in the
-- iteration log). 'other' is RESERVED — no v1 code path writes this value;
-- it exists so a user can tag a memory outside the three Tulving types
-- without a schema migration.

CREATE TYPE memory_type AS ENUM (
    'semantic',
    'episodic',
    'procedural',
    'other'
);


-- ---------------------------------------------------------------------------
-- 2. sessions
-- ---------------------------------------------------------------------------
-- A conversation session with an agent. Append-only metadata. `ended_at`
-- stays NULL until `memory.end_session(session_id)` is called explicitly
-- (v1 has no idle-timeout auto-detection — named as a future improvement
-- in the iteration log). `summary` is populated by the v1.5 `summarize()`
-- worker; NULL in v1.

CREATE TABLE sessions (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at    TIMESTAMPTZ NULL,
    summary     TEXT NULL
);


-- ---------------------------------------------------------------------------
-- 3. messages
-- ---------------------------------------------------------------------------
-- Short-term, append-only chat turns keyed by `session_id`. ON DELETE
-- CASCADE because deleting a session implies its messages go with it
-- (sessions are write-once-then-readonly after `ended_at`, so cascade is
-- safe).
--
-- `role` is a CHECK constraint, not an enum — the four canonical chat
-- roles (user/assistant/system/tool) are unlikely to expand, and a CHECK
-- is simpler to extend than a Postgres enum if they ever do.

CREATE TABLE messages (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id  UUID NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    role        TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system', 'tool')),
    content     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


-- ---------------------------------------------------------------------------
-- 4. memories
-- ---------------------------------------------------------------------------
-- Long-term, keyed by `user_id` — memories outlive sessions. Embedding
-- dimension `1024` matches Mistral's `mistral-embed`; if a user swaps
-- embedders to a different dimension, the column type must change and
-- existing embeddings must be re-embedded (see plan §4 "Embedder swap
-- caveat", and the future re-embed migration script in the iteration
-- log's "Future improvements named in iter 2").
--
-- `embedding_model TEXT NOT NULL` (iter 2 addition) records which model
-- produced the vector — populated automatically by the ingest service
-- from the configured `Embedder.name`. Enables a future re-embed
-- migration to detect mismatches.
--
-- `last_accessed_at TIMESTAMPTZ NULL` with NO DEFAULT (iter 2 semantics):
-- it stays NULL until `memory.touch(memory_id)` is called explicitly.
-- Eviction filter: `WHERE last_accessed_at IS NULL AND created_at < NOW()
-- - $interval`. The "once-touched-forever" implication is documented in
-- the iteration log's open-concerns section for iter 3 / Phase 6 review.
--
-- `consolidated_into_id` self-FK uses ON DELETE SET NULL: when an
-- evicted parent is removed, sources survive as independent rows rather
-- than cascade-die.
--
-- `consolidated_from_ids UUID[]` is a deliberate 1NF deviation (see inline
-- column comment). Phase 2.5 review accepted it; full rationale is inline.
--
-- `embedding_model TEXT NOT NULL` is application-enforced, not DB-enforced.
-- The domain FD `embedding → embedding_model` (a vector was produced by
-- exactly one model) is real but unrepresentable as a Postgres constraint.
-- The ingest service stamps this value from `Embedder.name` at write time;
-- a future re-embed migration script reads it to detect stale vectors.

CREATE TABLE memories (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id                 UUID NOT NULL,
    content                 TEXT NOT NULL,
    memory_type             memory_type NOT NULL,
    embedding               vector(1024) NOT NULL,
    embedding_model         TEXT NOT NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_accessed_at        TIMESTAMPTZ NULL,
    access_count            INTEGER NOT NULL DEFAULT 0
                            CHECK (access_count >= 0),
    consolidated_into_id    UUID NULL
                            REFERENCES memories (id) ON DELETE SET NULL,
    consolidated_from_ids   UUID[] NULL,
    -- ^ DESIGN NOTE (Phase 2.5 review): UUID[] is a deliberate 1NF deviation.
    -- The normalised form is a junction table (consolidated_id, source_id).
    -- Array retained because: (a) written ONCE at consolidation time and
    -- never updated — so no update/deletion anomaly surface exists in
    -- practice; (b) `deleted_memories` is a structural mirror — a junction
    -- table would require a parallel audit table and a three-statement
    -- eviction transaction, adding complexity to the hottest write path.
    -- If consolidation ever becomes mutable, migrate to a junction table.
    confidence              INTEGER NOT NULL DEFAULT 1
                            CHECK (confidence >= 1)
);


-- ---------------------------------------------------------------------------
-- 5. deleted_memories
-- ---------------------------------------------------------------------------
-- Audit table for evicted / removed rows (iter 2 addition). Same columns
-- as `memories` plus `deleted_at` and `deletion_reason`.
--
-- The `id` column is RE-USED — when `evict()` (or any deletion path)
-- moves a row, the original UUID is preserved so cross-table forensics
-- work without a constraint that would force both rows to coexist. There
-- is therefore NO foreign key from `deleted_memories.id` back to
-- `memories.id`; a memory exists in exactly one of the two tables at any
-- time.
--
-- `consolidated_into_id` is mirrored as a plain UUID (no FK) because the
-- parent may also have been moved into this table; an FK would block
-- legitimate eviction sequences.
--
-- `deletion_reason` is constrained to the three v1 values. To add a v2
-- value, extend the CHECK with an additive migration — one ALTER TABLE.
-- NOT an enum because CHECK is more readable in the migration and simpler
-- to extend inside a transaction (ALTER TYPE ADD VALUE is non-transactional
-- before Postgres 12; we are on Postgres 16 but the CHECK pattern remains
-- clearer for a controlled-vocabulary column whose values live in app code).

CREATE TABLE deleted_memories (
    id                      UUID PRIMARY KEY,
    user_id                 UUID NOT NULL,
    content                 TEXT NOT NULL,
    memory_type             memory_type NOT NULL,
    embedding               vector(1024) NOT NULL,
    embedding_model         TEXT NOT NULL,
    created_at              TIMESTAMPTZ NOT NULL,
    last_accessed_at        TIMESTAMPTZ NULL,
    access_count            INTEGER NOT NULL,
    consolidated_into_id    UUID NULL,
    consolidated_from_ids   UUID[] NULL,
    -- ^ same write-once 1NF deviation as memories.consolidated_from_ids;
    -- mirrored as-is on eviction. See inline note in memories table above.
    confidence              INTEGER NOT NULL,
    deleted_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deletion_reason         TEXT NOT NULL
                            CHECK (deletion_reason IN (
                                'eviction',
                                'user_request',
                                'consolidation_cleanup'
                            ))
);


-- ---------------------------------------------------------------------------
-- 6. Indexes
-- ---------------------------------------------------------------------------
-- Numbering matches er-diagram.md §2 "Index specification".
--
-- Index 1 — HNSW on memories.embedding.
-- m=16 / ef_construction=64 are pgvector defaults documented in the plan;
-- vector_cosine_ops because Mistral embeddings are L2-normalised so cosine
-- distance is the canonical similarity metric for our retrieval queries.

CREATE INDEX idx_memories_embedding_hnsw
    ON memories
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- Index 2 — composite B-tree for recency retrieval ("last N messages
-- from session X"). DESC on created_at matches `ORDER BY created_at DESC
-- LIMIT N` without a sort step.

CREATE INDEX idx_messages_session_created
    ON messages (session_id, created_at DESC);

-- Index 3 — single-column B-tree for the v1.5 eviction sweep. Eviction
-- queries `WHERE last_accessed_at IS NULL AND created_at < NOW() -
-- $interval`; the index supports the NULL-and-old probe.

CREATE INDEX idx_memories_last_accessed
    ON memories (last_accessed_at);

-- Index 4 — composite B-tree for filtered retrieval and consolidation
-- candidate fetch. `(user_id, memory_type)` order matches the WHERE
-- access pattern; lookups by user_id alone still use the leftmost prefix.

CREATE INDEX idx_memories_user_type
    ON memories (user_id, memory_type);

-- Index 5 — (iter 2 addition) single-column B-tree for retention sweeps
-- on the audit table. Queries like `DELETE FROM deleted_memories WHERE
-- deleted_at < NOW() - $retention` and "what got pruned last week?" are
-- both range scans on `deleted_at`.

CREATE INDEX idx_deleted_memories_deleted_at
    ON deleted_memories (deleted_at);

-- Implicit secondary index — explicit B-tree on memories.consolidated_into_id.
-- Not in plan §6's enumerated list, but added in iter 1 (retained in iter 2)
-- so Demo 2 Act 3's verification query (`SELECT * FROM memories WHERE
-- consolidated_into_id = $1`) is index-served. Small index, named purpose.

CREATE INDEX idx_memories_consolidated_into
    ON memories (consolidated_into_id)
    WHERE consolidated_into_id IS NOT NULL;


COMMIT;
