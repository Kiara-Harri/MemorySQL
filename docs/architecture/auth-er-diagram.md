# MemoryAuth — Full System ER Diagram

> Phase 1 — 2026-05-04. Combined schema: existing `memorysql` tables (with FK type changes on `sessions` and `memories`) plus new `memoryauth` tables (`users`, `external_identities`) and the v1.5 `audit_log`. Source of truth: `docs/security_plan.md` Section 5 and `docs/architecture/er-diagram.md`.
>
> The existing memory schema is modified in exactly one way: `sessions.user_id` and `memories.user_id` change from `TEXT` (trusted string) to `UUID FK -> users(id)`. Everything else in the memory schema is unchanged. New auth tables are additive.

---

## Legend

- All tables shown are v1 unless explicitly marked `[v1.5]`.
- FK changes on existing columns are annotated `"was TEXT, now UUID FK"` on the relationship label.
- The `[v1.5]` `audit_log` table is present in the diagram but distinguished by its label — it is built after v1 ships.
- Mermaid `erDiagram` uses `VECTOR_1024` for `vector(1024)` and `UUID_ARRAY` for `UUID[]` (notational compromise — actual SQL types are correct in the migration).

---

## ER diagram — full combined schema

```mermaid
erDiagram

    %% -----------------------------------------------------------------------
    %% AUTH SCHEMA — new tables (memoryauth migration)
    %% -----------------------------------------------------------------------

    USERS {
        UUID id PK "gen_random_uuid() — internal user identity"
        TEXT email "nullable — not all IdPs provide email"
        TEXT name "nullable — display name from IdP"
        TIMESTAMPTZ created_at "NOT NULL DEFAULT NOW()"
        TIMESTAMPTZ last_login_at "nullable — updated on each successful callback"
    }

    EXTERNAL_IDENTITIES {
        UUID id PK "gen_random_uuid()"
        UUID user_id FK "NOT NULL REFERENCES users(id) ON DELETE CASCADE"
        TEXT provider "NOT NULL — 'github', 'google', etc."
        TEXT external_id "NOT NULL — the IdP's own user identifier"
        TIMESTAMPTZ created_at "NOT NULL DEFAULT NOW()"
    }

    %% -----------------------------------------------------------------------
    %% MEMORY SCHEMA — existing tables, FK type changes on sessions + memories
    %% -----------------------------------------------------------------------

    SESSIONS {
        UUID id PK "gen_random_uuid()"
        UUID user_id FK "NOT NULL REFERENCES users(id) ON DELETE CASCADE -- was TEXT"
        TIMESTAMPTZ started_at "NOT NULL DEFAULT NOW()"
        TIMESTAMPTZ ended_at "NULL until end_session(session_id) called"
        TEXT summary "NULL in v1; populated by v1.5 summarize(session_id)"
    }

    MESSAGES {
        UUID id PK "gen_random_uuid()"
        UUID session_id FK "NOT NULL REFERENCES sessions(id) ON DELETE CASCADE"
        TEXT role "NOT NULL CHECK IN user|assistant|system|tool"
        TEXT content "NOT NULL — raw message text"
        TIMESTAMPTZ created_at "NOT NULL DEFAULT NOW()"
    }

    MEMORIES {
        UUID id PK "gen_random_uuid()"
        UUID user_id FK "NOT NULL REFERENCES users(id) ON DELETE CASCADE -- was TEXT"
        TEXT content "NOT NULL — the fact / event / procedure"
        MEMORY_TYPE memory_type "NOT NULL — semantic | episodic | procedural | other"
        VECTOR_1024 embedding "NOT NULL — Mistral mistral-embed default; HNSW indexed"
        TEXT embedding_model "NOT NULL — e.g. mistral-embed; stamped by ingest service"
        TIMESTAMPTZ created_at "NOT NULL DEFAULT NOW()"
        TIMESTAMPTZ last_accessed_at "NULL on insert; set only by touch(memory_id)"
        INTEGER access_count "NOT NULL DEFAULT 0 CHECK >= 0"
        UUID consolidated_into_id FK "NULL — REFERENCES memories(id) ON DELETE SET NULL"
        UUID_ARRAY consolidated_from_ids "NULL — source IDs on consolidated rows"
        INTEGER confidence "NOT NULL DEFAULT 1 CHECK >= 1"
    }

    DELETED_MEMORIES {
        UUID id PK "preserved original memories.id — NO FK back to memories"
        UUID user_id "NOT NULL — mirrored from memories at eviction time"
        TEXT content "NOT NULL — mirrored"
        MEMORY_TYPE memory_type "NOT NULL — mirrored"
        VECTOR_1024 embedding "NOT NULL — mirrored (kept for forensic audits)"
        TEXT embedding_model "NOT NULL — mirrored"
        TIMESTAMPTZ created_at "NOT NULL — original creation time"
        TIMESTAMPTZ last_accessed_at "NULL — mirrored"
        INTEGER access_count "NOT NULL — mirrored"
        UUID consolidated_into_id "NULL — mirrored; plain UUID, no FK"
        UUID_ARRAY consolidated_from_ids "NULL — mirrored"
        INTEGER confidence "NOT NULL — mirrored"
        TIMESTAMPTZ deleted_at "NOT NULL DEFAULT NOW()"
        TEXT deletion_reason "NOT NULL CHECK IN eviction|user_request|consolidation_cleanup"
    }

    %% -----------------------------------------------------------------------
    %% v1.5 AUDIT TABLE — distinguished, deferred
    %% -----------------------------------------------------------------------

    AUDIT_LOG_V15 {
        UUID id PK "gen_random_uuid() [v1.5 table]"
        UUID user_id FK "REFERENCES users(id) ON DELETE SET NULL -- null after user deletion"
        TEXT action "NOT NULL — login|memory_delete|user_delete|etc."
        TEXT target_type "nullable — memory|session|user|etc."
        UUID target_id "nullable — the affected row UUID"
        JSONB metadata "nullable — arbitrary context"
        TIMESTAMPTZ occurred_at "NOT NULL DEFAULT NOW()"
    }

    %% -----------------------------------------------------------------------
    %% RELATIONSHIPS
    %% -----------------------------------------------------------------------

    %% Auth schema relationships
    USERS ||--o{ EXTERNAL_IDENTITIES : "has many IdP identities\n(one per provider)"
    USERS ||--o{ AUDIT_LOG_V15 : "[v1.5] has many\naudit entries"

    %% FK changes: users -> sessions -> messages (chain)
    USERS ||--o{ SESSIONS : "owns\n(was TEXT, now UUID FK)"
    SESSIONS ||--o{ MESSAGES : "has many messages"

    %% FK change: users -> memories (direct ownership)
    USERS ||--o{ MEMORIES : "owns\n(was TEXT, now UUID FK)"

    %% Self-FK on memories (consolidation)
    MEMORIES ||--o{ MEMORIES : "consolidated_into\n(self-FK ON DELETE SET NULL)"
```

---

## Schema change summary — what changes vs what is new

| Table | Status | Change |
|---|---|---|
| `users` | New | Primary user table. Every other user-data table FKs to this. |
| `external_identities` | New | IdP identity mapping. UNIQUE(provider, external_id) prevents collision. |
| `sessions` | Modified | `user_id` column type: `TEXT` -> `UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE`. |
| `messages` | Unchanged | Links to `sessions`; user context reachable via join. |
| `memories` | Modified | `user_id` column type: `TEXT` -> `UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE`. |
| `deleted_memories` | Unchanged | Audit table for evicted rows. `user_id` is a plain UUID (no FK — parent row has been deleted). |
| `audit_log` | New (v1.5) | Every sensitive operation writes here. `ON DELETE SET NULL` preserves audit entries after user deletion. |

---

## FK behaviour — cascade rules

| FK | Defined on | Cascade rule | Reason |
|---|---|---|---|
| `external_identities.user_id -> users(id)` | `external_identities` | ON DELETE CASCADE | Deleting a user removes all their IdP identity mappings. |
| `sessions.user_id -> users(id)` | `sessions` | ON DELETE CASCADE | Deleting a user removes all their sessions (and via cascade, their messages). |
| `messages.session_id -> sessions(id)` | `messages` | ON DELETE CASCADE | Deleting a session removes its messages (unchanged from v1). |
| `memories.user_id -> users(id)` | `memories` | ON DELETE CASCADE | Deleting a user removes all their memories. Core GDPR guarantee. |
| `memories.consolidated_into_id -> memories(id)` | `memories` | ON DELETE SET NULL | Evicting a consolidated parent leaves sources as independent rows (unchanged from v1). |
| `audit_log.user_id -> users(id)` | `audit_log` (v1.5) | ON DELETE SET NULL | Audit entries persist after user deletion (dissociated, not deleted). Compliance requirement. |

---

## Notes on the diagram

- **`deleted_memories` has no FK arrow to `users`** — this is intentional and unchanged from v1. When a user is deleted, their memories cascade-delete from `memories` into `deleted_memories` only if the eviction happened before the user deletion. In practice, `users.delete()` cascades through `memories` directly; `deleted_memories` is an audit table of rows that were evicted via the normal eviction path, not the deletion path. The `user_id` in `deleted_memories` is a plain UUID with no FK — the original user may no longer exist.

- **`external_identities` UNIQUE constraint** — `UNIQUE(provider, external_id)` is the structural guarantee against identity collision. Two different GitHub accounts cannot map to the same internal user without explicit linking. This constraint is what makes the OAuth callback safe to run idempotently.

- **`memories.user_id` FK type change** — this is the single most important schema change for the security guarantee. In the original memory project, `user_id` was `TEXT` — a trusted string the caller supplied. As a UUID FK to `users(id)`, Postgres now structurally rejects any write with a non-existent user. The application cannot accidentally write a memory for a user who doesn't exist; the query can only return rows owned by that specific UUID.

- **Self-FK on `memories.consolidated_into_id`** is unchanged from v1. `ON DELETE SET NULL` means evicting a consolidated parent leaves its source rows as independent memories rather than cascade-deleting them.

- **v1.5 `audit_log`** is shown as `AUDIT_LOG_V15` in the diagram name to make its deferred status immediately visible. The table name in the migration will be `audit_log`. It is structurally ready to add as a separate migration file when v1.5 begins.

- **Mermaid type notation** — `VECTOR_1024` renders `vector(1024)`, `UUID_ARRAY` renders `UUID[]`, `MEMORY_TYPE` renders the `memory_type` Postgres enum. These are diagram readability choices; the migration SQL uses the correct Postgres types.
