# Validation — MemorySQL

This document describes what the automated test suite proves about MemorySQL and its auth layer. Written for a technical reader who wants to understand the guarantees the suite provides, not the mechanics of how the tests run.

---

## Core library — memorysql

All tests require either a real Postgres+pgvector instance (integration tests) or nothing at all (unit tests).

### Unit tests

**Smoke / import (`test_smoke.py`)**
The package is importable and exposes every public symbol (`configure`, `add_message`, `add_memory`, `retrieve`, `consolidate`, `touch`, `end_session`, `turn`). If any of these is missing from `__all__`, all downstream tests lose their grounding.

**Type contract (`test_types.py`)**
The `MemoryType` and `RetrievalMode` enums carry the exact lowercase string values the Postgres schema uses. Each of the three public domain dataclasses (`Memory`, `Session`, `Message`) is frozen (mutation raises `FrozenInstanceError`) and uses `__slots__` (no per-instance `__dict__`). Field types accepted at construction match the types the database row mapper returns. A drift between the Python enum and the SQL enum would cause silent INSERT failures; this test is the tripwire.

**Embedder protocol (`test_embedder.py`)**
`Embedder` is a structural Protocol. Any object with `dim`, `name`, and `embed(text)` passes the runtime check; an object missing `embed` does not. `MistralEmbedder` itself satisfies the protocol and raises `EmbedderError` (not a raw SDK error) when no API key is available. `MockEmbedder` produces 1024-element L2-normalised float lists, is deterministic across calls, and matches the `vector(1024)` column dimension. Regression here would silently break every integration test that depends on the embedder fixture.

**Database guards (`test_db.py`)**
`get_connection` raises `MemorySQLError` (not a psycopg driver error) when passed `None` or an empty string. `apply_migrations` is idempotent: running it a second time against an already-migrated schema does not insert duplicate rows into `_schema_migrations`. The idempotency test requires a live database and skips otherwise.

**Configure guard (`test_api_configure.py`)**
Every public operation (`add_message`, `add_memory`, `retrieve`, `touch`, `end_session`) raises `MemorySQLError` when called before `configure()` has been called. The guard fires before any SQL is issued, so no partial state is written. This test runs without a database.

**Worker vector maths (`test_workers_unit.py`)**
The three pure-Python helpers that underpin consolidation are verified analytically using known one-hot unit vectors. `_cosine_similarity` returns 1.0 for identical vectors and 0.0 for orthogonal ones. `_average_and_normalise` always returns an L2-normalised result regardless of input count. `_cluster_indices` groups identical vectors into one cluster, produces no clusters for orthogonal inputs, and handles edge cases (empty list, single vector) by returning an empty list rather than crashing. A regression in any of these would silently change which memories get consolidated.

---

### Integration tests

**Ingest — messages and memories (`test_ingest.py`)**
`add_message` persists the role and content to the `messages` table verbatim, returns a UUID, and generates distinct UUIDs across consecutive calls. The `messages.role` CHECK constraint is enforced: an invalid role surfaces as an error. `add_memory` stores content, memory_type, and user_id faithfully; stamps `embedding_model` from the configured embedder; defaults `confidence` to 1, `access_count` to 0, and `last_accessed_at` to NULL; honours a caller-supplied confidence value; and correctly round-trips a `consolidated_from_ids` UUID array.

**Retrieval across all three modes (`test_retrieve.py`)**
`retrieve()` in RECENCY mode returns `Memory` dataclass instances ordered by `created_at DESC`, respects `top_k`, returns an empty list for a user with no memories, and filters by `memory_type` when supplied. SEMANTIC mode exercises the pgvector HNSW path: it returns typed `Memory` instances, respects `top_k`, and handles an empty index gracefully. HYBRID mode (the default) covers the same contracts plus verifying that non-unity weights (e.g., `semantic_weight=1.0, recency_weight=0.0`) are accepted without error. Across all modes, every returned element is a `Memory` instance and `memory_type` is a `MemoryType` enum rather than a raw string.

**Access tracking and session lifecycle (`test_touch_session.py`)**
`touch()` transitions `last_accessed_at` from NULL to a timestamp, increments `access_count` by one per call (not a set-to-one), and is a silent no-op on an unknown ID. `end_session()` sets `sessions.ended_at` from NULL to a timestamp and is idempotent across repeated calls.

**Turn context manager (`test_turn.py`)**
`turn()` writes the user message to the database on entry, exposes a `context` list of retrieved memories, conditionally writes an assistant message on exit only when `record_assistant_response()` was called inside the block, and writes no assistant row when that call is omitted. A full round-trip produces exactly two messages (user + assistant) in the session.

**Workers — dedupe, evict, consolidate (`test_workers_integration.py`)**
`dedupe_check` returns False for a user with no memories, returns True for identical-text re-insertion (cosine distance 0 < 0.1 threshold), and returns False for genuinely distinct content. `evict` moves a memory whose `created_at` has been backdated past 30 days (and `last_accessed_at` is NULL) to `deleted_memories` with `deletion_reason='eviction'`, skips a recently created memory, and skips a touched memory even when old. `consolidate` short-circuits to an empty list when fewer than two episodics exist, and on two identical-content episodics it creates one new SEMANTIC memory with `consolidated_from_ids` pointing at both sources and sets `consolidated_into_id` on each source row.

---

### What is NOT tested

- **Concurrent callers**: no test exercises two connections writing to the same user simultaneously.
- **`summarize` and `promote` workers**: both are implemented but have no tests — they depend on a caller-supplied LLM callable.
- **Async frameworks**: the library is synchronous. Compatibility with asyncio is untested.
- **High-volume consolidation**: clustering is O(m²) per user. Performance at scale is not covered.
- **Real Mistral embeddings**: integration tests all use `MockEmbedder`.

---

### Test infrastructure

**MockEmbedder** is a deterministic 1024-dimensional embedder defined in `tests/conftest.py`. It derives vectors from an MD5-seeded RNG and L2-normalises the result. It requires no API key and is the embedder used for all integration tests.

**Fixture chain**: `db_connection` opens a single psycopg connection for the session (skipping if `MEMORYSQL_TEST_DSN` is unset), applies migrations, and yields the connection. `clean_db` (opt-in) truncates all tables after each test. `configured_db` composes both and tears down API module state on exit.

**Why a real Postgres is required**: pgvector's HNSW index, the `vector(1024)` column type, UUID generation, CHECK constraints, and array columns cannot be substituted with an in-memory SQLite database.

---

## Auth layer — memoryauth

### How to run

No-DB tests (pure auth + dataclass — no Postgres required):

```bash
uv run pytest tests/test_memoryauth_security.py -v -k "no_secret or frozen or state_mismatch or roundtrip"
```

Full suite (requires `MEMORYSQL_TEST_DSN` with both migrations applied):

```bash
uv run pytest tests/test_memoryauth_security.py -v
```

### Layer 1 — Token security (C1)

These tests prove that a misconfigured deployment cannot mint or accept JWTs without a real signing key. `pyjwt` accepts an empty string as an HS256 key and would otherwise produce effectively-unsigned tokens; the C1 guard rejects both `None` and `""` before any `jwt.encode` or `jwt.decode` call. The roundtrip test confirms the encode-decode path works end-to-end once a real secret is set.

- `test_create_token_no_secret_raises`
- `test_verify_token_no_secret_raises`
- `test_jwt_roundtrip`

### Layer 2 — CSRF resistance (C4)

This test proves the OAuth callback rejects state-parameter mismatches before any HTTP traffic to GitHub. Without this guard, an attacker could forge a callback with their own `code` and a stolen victim's state cookie, binding the victim's GitHub identity to the attacker's session. The check fires as the very first statement in `handle_callback`.

- `test_handle_callback_state_mismatch_raises`

### Layer 3 — Ownership enforcement (C2, C3)

These tests prove that a verified user cannot mutate another user's data by guessing or leaking a session or memory UUID. `ScopedMemory` runs an explicit `SELECT user_id FROM ...` ownership check before delegating any write to `memorysql`, and raises `MemoryAuthError` when the row is missing or owned by someone else. A valid token for Alice does not authorise Alice to touch Bob's rows.

- `test_add_message_foreign_session_raises`
- `test_touch_foreign_memory_raises`
- `test_end_session_foreign_session_raises`

### Dataclass integrity (C5)

This test proves that `User` is `@dataclass(frozen=True)`, so once `handle_callback` returns a verified identity, no downstream code can swap the bound user by reassigning a field.

- `test_user_is_frozen`

### Attack surface — JWT replay after deletion

This test proves that a cryptographically valid JWT is not sufficient to authenticate — the user row must still exist. After deletion, `users.get_by_id` returns `None`, which the framework helpers map to HTTP 401.

- `test_jwt_replay_deleted_user`
