-- MemoryAuth — auth migration reversal (0002 down).
--
-- Reverses migrations/0002_auth.sql exactly. After running this script the
-- schema returns to the post-0001 state: sessions.user_id and
-- memories.user_id are plain TEXT NOT NULL columns, and the auth tables
-- are gone.
--
-- Order matters: drop the FK columns BEFORE dropping the parent table,
-- otherwise the DROP TABLE fails on dependent constraints. The DROP TABLE
-- ... CASCADE form would also work but is more aggressive than needed.
--
-- Apply with:
--   psql -U memorysql -d memorysql -f migrations/0002_auth_down.sql

BEGIN;

-- ---------------------------------------------------------------------------
-- 1. memories.user_id   UUID FK  ->  TEXT
-- ---------------------------------------------------------------------------

DROP INDEX IF EXISTS idx_memories_user_type;

ALTER TABLE memories
    DROP COLUMN user_id;

ALTER TABLE memories
    ADD COLUMN user_id TEXT NOT NULL;

CREATE INDEX idx_memories_user_type
    ON memories (user_id, memory_type);


-- ---------------------------------------------------------------------------
-- 2. sessions.user_id   UUID FK  ->  TEXT
-- ---------------------------------------------------------------------------

ALTER TABLE sessions
    DROP COLUMN user_id;

ALTER TABLE sessions
    ADD COLUMN user_id TEXT NOT NULL;


-- ---------------------------------------------------------------------------
-- 3. external_identities
-- ---------------------------------------------------------------------------

DROP TABLE external_identities;


-- ---------------------------------------------------------------------------
-- 4. users  (drop partial unique index first, then table)
-- ---------------------------------------------------------------------------

DROP INDEX IF EXISTS users_email_unique;

DROP TABLE users;


COMMIT;
