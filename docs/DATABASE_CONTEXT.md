# Database Context

## Overview

One Postgres database (`memorysql`) running Postgres 16 with two extensions:
- **`vector`** (pgvector) — stores and indexes 1024-dimension embedding vectors
- **`pgcrypto`** — provides `gen_random_uuid()` for primary key generation

The schema is applied in two migrations:

| Migration | File | What it adds |
|---|---|---|
| `0001_initial.sql` | Core memory schema | 4 tables, 6 indexes |
| `0002_auth.sql` | Auth schema | 2 new tables, converts `user_id` columns to hard FKs |

---

## Tables

### `users` *(added by 0002)*
The central identity table. Every user-owned row in the system FKs back here.

| Column | Type | Notes |
|---|---|---|
| `id` | `UUID PK` | Internal identity — never the IdP's ID |
| `email` | `TEXT NULL` | Not all OAuth providers expose it |
| `name` | `TEXT NULL` | Display name from the IdP |
| `created_at` | `TIMESTAMPTZ` | First login |
| `last_login_at` | `TIMESTAMPTZ NULL` | Updated on each successful OAuth callback |

**Index:** `users_email_unique` — partial UNIQUE on `email WHERE email IS NOT NULL`. Prevents two users sharing the same email while allowing multiple `NULL` emails (providers that don't expose it).

---

### `external_identities` *(added by 0002)*
Maps OAuth provider identities (e.g. GitHub user ID `12345`) to an internal `users.id`. IdP-agnostic — adding Google is a new row, not a schema change.

| Column | Type | Notes |
|---|---|---|
| `id` | `UUID PK` | |
| `user_id` | `UUID FK → users(id)` | ON DELETE CASCADE |
| `provider` | `TEXT NOT NULL` | e.g. `'github'`, `'google'` |
| `external_id` | `TEXT NOT NULL` | The IdP's own user ID |
| `created_at` | `TIMESTAMPTZ` | |

**Constraint:** `UNIQUE(provider, external_id)` — structurally prevents two IdP accounts mapping to the same user, and makes the OAuth callback safely idempotent.

---

### `sessions`
One row per conversation thread. Memories outlive sessions; sessions are the short-term container.

| Column | Type | Notes |
|---|---|---|
| `id` | `UUID PK` | |
| `user_id` | `UUID FK → users(id)` | ON DELETE CASCADE. Was `TEXT` before 0002. |
| `started_at` | `TIMESTAMPTZ` | Default `NOW()` |
| `ended_at` | `TIMESTAMPTZ NULL` | Set by `memory.end_session()`. NULL = still active. |
| `summary` | `TEXT NULL` | Populated by the `summarise()` worker; NULL in v1. |

---

### `messages`
Short-term chat turns, keyed to a session. Deleted with the session.

| Column | Type | Notes |
|---|---|---|
| `id` | `UUID PK` | |
| `session_id` | `UUID FK → sessions(id)` | ON DELETE CASCADE |
| `role` | `TEXT NOT NULL` | CHECK IN (`user`, `assistant`, `system`, `tool`) |
| `content` | `TEXT NOT NULL` | Raw message text, no truncation |
| `created_at` | `TIMESTAMPTZ` | Default `NOW()` |

**Index:** `idx_messages_session_created` — composite B-tree on `(session_id, created_at DESC)` — powers the recency retrieval query `ORDER BY created_at DESC LIMIT N` with no sort step.

---

### `memories`
The core long-term store. User-scoped, vector-embedded, with full lifecycle metadata.

| Column | Type | Notes |
|---|---|---|
| `id` | `UUID PK` | |
| `user_id` | `UUID FK → users(id)` | ON DELETE CASCADE. Was `TEXT` before 0002. |
| `content` | `TEXT NOT NULL` | The fact / event / procedure as a string |
| `memory_type` | `ENUM NOT NULL` | `semantic` \| `episodic` \| `procedural` \| `other` |
| `embedding` | `vector(1024) NOT NULL` | Mistral `mistral-embed` by default; HNSW indexed |
| `embedding_model` | `TEXT NOT NULL` | e.g. `'mistral-embed'`; stamped by ingest service — enables future re-embed migration |
| `created_at` | `TIMESTAMPTZ` | |
| `last_accessed_at` | `TIMESTAMPTZ NULL` | No default. Set only by `memory.touch()`. NULL = never accessed. |
| `access_count` | `INTEGER` | Default 0, CHECK >= 0. Frequency signal for eviction. |
| `consolidated_into_id` | `UUID FK → memories(id)` | ON DELETE SET NULL. Non-null = this row was absorbed into another. |
| `consolidated_from_ids` | `UUID[] NULL` | On consolidated rows: the source IDs. Deliberate 1NF deviation — written once, never updated. |
| `confidence` | `INTEGER` | Default 1, CHECK >= 1. Raised to cluster size on consolidation. |

**Indexes on `memories`:**

| Index | Type | Purpose |
|---|---|---|
| `idx_memories_embedding_hnsw` | HNSW, cosine, m=16 | Semantic & hybrid retrieval — O(log n) ANN lookup |
| `idx_memories_user_type` | B-tree `(user_id, memory_type)` | Filtered retrieval + consolidation candidate fetch |
| `idx_memories_last_accessed` | B-tree `(last_accessed_at)` | Eviction sweep: `WHERE last_accessed_at IS NULL AND created_at < NOW() - $interval` |
| `idx_memories_consolidated_into` | B-tree `(consolidated_into_id) WHERE NOT NULL` | Fast "find all sources of this consolidated memory" lookup |

---

### `deleted_memories`
Audit table. When a memory is evicted, the row is moved here (INSERT + DELETE in one transaction) rather than hard-deleted. The `memories` table stays clean for retrieval.

Mirrors every column from `memories` plus two extras:

| Column | Type | Notes |
|---|---|---|
| `id` | `UUID PK` | Same UUID as the original `memories.id` — preserved for forensics. No FK back to `memories`. |
| *(all other memories columns)* | *(mirrored)* | Snapshot at eviction time |
| `deleted_at` | `TIMESTAMPTZ NOT NULL` | When the move happened |
| `deletion_reason` | `TEXT NOT NULL` | CHECK IN (`eviction`, `user_request`, `consolidation_cleanup`) |

**Index:** `idx_deleted_memories_deleted_at` — B-tree for retention sweeps and audit range queries.

---

## FK Cascade Chain

```
users
 ├── external_identities  (CASCADE delete)
 ├── sessions             (CASCADE delete)
 │    └── messages        (CASCADE delete)
 └── memories             (CASCADE delete)
      └── consolidated_into_id → memories  (SET NULL on parent delete)
```

Deleting a user removes everything they own in a single FK cascade.

---

## Deferred: `audit_log` *(v1.5, not yet built)*

Planned table to record every sensitive operation (`login`, `memory_delete`, `user_delete`, etc.). Its `user_id` FK uses `ON DELETE SET NULL` so audit entries survive after a user is deleted. The schema is documented in `docs/architecture/auth-er-diagram.md` but the migration has not been written yet.
