# Validation — MemorySQL

This document describes what the automated test suite proves about MemorySQL. It is written for a technical reader who wants to understand the guarantees the suite provides, not the mechanics of how the tests run. All tests require either a real Postgres+pgvector instance (integration tests) or nothing at all (unit tests).

---

## What the test suite proves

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

## What is NOT tested

- **Concurrent callers**: no test exercises two connections writing to the same user simultaneously. Row-level locking behaviour under concurrency is unverified.
- **`summarize` and `promote` workers**: both workers are implemented but have no tests. They depend on a caller-supplied LLM callable, and no mock LLM fixture exists in the suite.
- **Async frameworks**: the library is synchronous (psycopg blocking mode). Compatibility with asyncio event loops (e.g., wrapping in `asyncio.to_thread`) is untested.
- **High-volume consolidation**: clustering is O(m²) per user. Performance at scale (thousands of episodics) is not covered.
- **Re-embedding migration**: `embedding_model` is stamped per row to support future re-embed runs, but no migration logic or test for it exists yet.
- **Real Mistral embeddings**: integration tests all use `MockEmbedder`. Semantic ranking quality with production embeddings is not verified.

---

## Test infrastructure

**MockEmbedder** is a deterministic 1024-dimensional embedder defined in `tests/conftest.py`. It derives vectors from an MD5-seeded RNG and L2-normalises the result, so the same text always yields the same unit vector and cosine similarity behaves correctly. It requires no API key and is the embedder used for all integration tests.

**Fixture chain**: `db_connection` opens a single psycopg connection for the session (skipping if `MEMORYSQL_TEST_DSN` is unset), applies migrations, and yields the connection. `clean_db` (opt-in, not autouse) truncates all tables after each test to guarantee isolation. `configured_db` composes both: it calls `memorysql.configure()` with the test DSN and a fresh `MockEmbedder`, and tears down the API module state on exit so the `clean_db` TRUNCATE can acquire locks cleanly.

**Why a real Postgres is required**: pgvector's HNSW index, the `vector(1024)` column type, UUID generation, CHECK constraints, and array columns cannot be substituted with an in-memory SQLite database. Integration tests must run against a real Postgres instance with the `pgvector` extension installed.
