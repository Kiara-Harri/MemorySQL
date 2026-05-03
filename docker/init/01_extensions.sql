-- MemorySQL — Postgres extensions.
--
-- Runs once, at first container start, via the official Postgres image's
-- /docker-entrypoint-initdb.d hook (see docker-compose.yml).
--
-- Idempotent on purpose: `IF NOT EXISTS` lets a developer mount this
-- against an existing volume without error.

CREATE EXTENSION IF NOT EXISTS vector;

-- pgcrypto is used for `gen_random_uuid()` in the migration's UUID PK
-- defaults. Postgres 16 also exposes `gen_random_uuid()` natively without
-- the extension, but enabling pgcrypto keeps us portable to older
-- Postgres versions and to managed environments where the native function
-- might be locked behind a search_path quirk.
CREATE EXTENSION IF NOT EXISTS pgcrypto;
