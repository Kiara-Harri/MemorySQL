-- MemoryAuth — auth migration (0002).
--
-- Clean slate assumed — no existing user rows. sessions/memories.user_id
-- was TEXT; now UUID FK to users(id).
--
-- Adds the auth schema (`users`, `external_identities`) and converts the
-- two existing user_id columns from trusted-string TEXT into hard FKs.
-- After this migration:
--   * Postgres rejects writes with a non-existent user_id (FK enforcement).
--   * Deleting a user cascades through every owned row (CASCADE).
--   * The UNIQUE(provider, external_id) on external_identities prevents
--     two IdP accounts from mapping to the same internal user.
--
-- Source of truth:
--   docs/security_plan.md §5
--   docs/architecture/auth-er-diagram.md
--   docs/architecture/auth-component-diagram.md
--
-- Apply with:
--   psql -U memorysql -d memorysql -f migrations/0002_auth.sql
--
-- Reversal: migrations/0002_auth_down.sql

BEGIN;

-- ---------------------------------------------------------------------------
-- 0. Pre-flight guard (Phase 2.5 review — R15)
-- ---------------------------------------------------------------------------
-- This migration performs a destructive DROP COLUMN + ADD COLUMN on
-- sessions.user_id and memories.user_id. It assumes a clean slate: no
-- existing rows in either table. If rows exist the column data is
-- unrecoverable after DROP COLUMN. This guard aborts the migration with a
-- clear message rather than silently destroying data.

DO $$
BEGIN
    IF (SELECT COUNT(*) FROM sessions) > 0
    OR (SELECT COUNT(*) FROM memories) > 0 THEN
        RAISE EXCEPTION
            'Migration 0002 requires empty sessions and memories tables. '
            'This migration performs a destructive column-type change '
            '(DROP COLUMN + ADD COLUMN). Export and re-import existing rows '
            'with valid user UUIDs before applying.';
    END IF;
END $$;


-- ---------------------------------------------------------------------------
-- 1. users
-- ---------------------------------------------------------------------------
-- The application's notion of a user. One row per human, created on first
-- OAuth login. `id` is OURS (gen_random_uuid()), never the IdP's identifier
-- — every other user-data column FKs to this column.

CREATE TABLE users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email           TEXT NULL,
    name            TEXT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_login_at   TIMESTAMPTZ NULL
);

-- Partial UNIQUE index on email (Phase 2.5 review — R24).
-- Prevents two distinct users from sharing the same non-NULL email address,
-- which would create a latent account-takeover path when multi-IdP email
-- linking is introduced in v1.5. NULL emails (IdPs that do not expose email)
-- are excluded from the constraint — multiple NULL rows are permitted.
CREATE UNIQUE INDEX users_email_unique
    ON users (email)
    WHERE email IS NOT NULL;


-- ---------------------------------------------------------------------------
-- 2. external_identities
-- ---------------------------------------------------------------------------
-- The mapping from an IdP's identifier to our internal user_id. IdP-agnostic
-- by design — adding Google later is a new row, not a schema change.
-- UNIQUE(provider, external_id) is the structural guarantee against identity
-- collision; ON DELETE CASCADE makes account deletion a one-query operation.

CREATE TABLE external_identities (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    provider        TEXT NOT NULL,
    external_id     TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (provider, external_id)
);

CREATE INDEX external_identities_user_id_idx
    ON external_identities (user_id);


-- ---------------------------------------------------------------------------
-- 3. sessions.user_id   TEXT  ->  UUID NOT NULL FK -> users(id)
-- ---------------------------------------------------------------------------
-- Clean slate: no existing rows, so we drop and recreate the column rather
-- than ALTER TYPE with a USING clause (which would fail on TEXT values that
-- aren't valid UUIDs). The column ordering changes slightly but ordering is
-- not part of the public contract.

ALTER TABLE sessions
    DROP COLUMN user_id;

ALTER TABLE sessions
    ADD COLUMN user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE;


-- ---------------------------------------------------------------------------
-- 4. memories.user_id   TEXT  ->  UUID NOT NULL FK -> users(id)
-- ---------------------------------------------------------------------------
-- Same change as sessions. Note: the existing composite index
-- idx_memories_user_type was built on the TEXT column. Dropping the column
-- drops the index; we recreate it after the ADD COLUMN so retrieval queries
-- continue to use it.

DROP INDEX IF EXISTS idx_memories_user_type;

ALTER TABLE memories
    DROP COLUMN user_id;

ALTER TABLE memories
    ADD COLUMN user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE;

CREATE INDEX idx_memories_user_type
    ON memories (user_id, memory_type);


COMMIT;
