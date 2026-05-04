# MemorySQL — Locked Function Signatures (Phase 3)

> **This document is the Phase 3 contract.** Phase 4 builders implement against it.
> If a stub in source disagrees with this document, the document wins.
> Change this document only through a coordinator-approved revision; update stubs to match.
>
> Last updated: 2026-05-03 (Phase 3 lock).

---

## 1. Public API — `memorysql.api`

These are the six operations a caller interacts with directly, plus the `turn()` context manager.

### Constants

| Name | Type | Value | Purpose |
|---|---|---|---|
| `DEFAULT_SEMANTIC_WEIGHT` | `float` | `0.7` | Default weight for HNSW score in hybrid retrieval |
| `DEFAULT_RECENCY_WEIGHT` | `float` | `0.3` | Default weight for recency score in hybrid retrieval |

### Functions

---

#### `add_message`

```python
def add_message(
    session_id: UUID,
    role: str,
    content: str,
) -> UUID
```

Append a chat turn to a session. Returns the new `messages.id`.

`role` must be one of `'user' | 'assistant' | 'system' | 'tool'` — enforced by the DB CHECK constraint; callers that pass an invalid role get a `psycopg` constraint error.

---

#### `add_memory`

```python
def add_memory(
    user_id: UUID,
    content: str,
    memory_type: MemoryType,
    *,
    confidence: int = 1,
    consolidated_from_ids: list[UUID] | None = None,
) -> UUID
```

Insert a long-term memory under `user_id`. Returns the new `memories.id`.

`consolidated_from_ids` is `None` for normal ingest; set by `workers.consolidate()` when writing the merged semantic memory. `confidence` starts at 1 (the memory supports itself) and rises with consolidation.

---

#### `retrieve`

```python
def retrieve(
    query: str,
    user_id: UUID,
    *,
    mode: RetrievalMode = RetrievalMode.HYBRID,
    top_k: int = 5,
    memory_type: MemoryType | None = None,
    semantic_weight: float = DEFAULT_SEMANTIC_WEIGHT,
    recency_weight: float = DEFAULT_RECENCY_WEIGHT,
) -> list[Memory]
```

Retrieve the top-`k` memories relevant to `query` for the given user.

- `mode=HYBRID` (default): HNSW over-fetch (LIMIT 50) then re-rank by `semantic_weight * cosine_sim + recency_weight * recency_score`, return top `k`.
- `mode=SEMANTIC`: pure HNSW, no recency re-rank.
- `mode=RECENCY`: ORDER BY `created_at DESC`, no embedding.
- `memory_type` filters to a single Tulving category; `None` searches all.
- `semantic_weight + recency_weight` need not sum to 1.0 — they are applied as a linear combination, not a probability distribution.

Returns `list[Memory]` (typed, frozen dataclass — see §4). Empty list if no memories exist for `user_id`.

---

#### `consolidate`

```python
def consolidate(user_id: UUID) -> list[UUID]
```

Cluster near-duplicate episodic memories for `user_id` into merged semantic memories. Returns the ids of the new semantic memories created.

This is the public entry point; it delegates to `workers.consolidate()` internally.

---

#### `touch`

```python
def touch(memory_id: UUID) -> None
```

Set `memories.last_accessed_at = NOW()` and increment `memories.access_count` for the given id. Idempotent — safe to call multiple times.

Eviction (v1.5) filters `WHERE last_accessed_at IS NULL`; calling `touch()` on a memory protects it from eviction permanently under the v1 eviction rule (documented as "once-touched-forever" in the iteration log; flagged for Phase 6 review).

---

#### `end_session`

```python
def end_session(session_id: UUID) -> None
```

Set `sessions.ended_at = NOW()`. Idempotent.

Calling this is the caller's signal that the session is complete. The v1.5 workers `summarize()` and `promote()` are typically called after `end_session()` to extract long-term memories from the closed session.

---

#### `turn` (context manager)

```python
@contextmanager
def turn(
    session_id: UUID,
    user_id: UUID,
    user_message: str,
    *,
    top_k: int = 5,
    mode: RetrievalMode = RetrievalMode.HYBRID,
) -> Iterator[_Turn]
```

Convenience wrapper. On `__enter__`: calls `retrieve()` and writes the user message via `add_message()`. Yields a `_Turn` object. On `__exit__`: writes the assistant message if `turn.record_assistant_response()` was called.

```python
with memory.turn(session_id, user_id, user_msg) as turn:
    reply = my_llm(turn.context, user_msg)
    turn.record_assistant_response(reply)
```

#### `_Turn`

```python
class _Turn:
    context: list[Memory]

    def record_assistant_response(self, content: str) -> None: ...
```

`context` is the list returned by `retrieve()`. `record_assistant_response()` stages the assistant turn; the write happens on context manager exit. Not intended to be instantiated directly by callers.

---

## 2. v1.5 Workers — `memorysql.workers`

Plain callable functions — no scheduling, no transport. Callers invoke these explicitly (via `make`, `cron`, application code, etc.). Implementation in Phase 4.

---

#### `workers.consolidate`

```python
def consolidate(user_id: UUID, *, llm_verify: Callable[[str], bool] | None = None) -> list[UUID]
```

Cluster near-duplicate episodics for `user_id` and write merged semantic memories. Returns the ids of the new memories written.

Pairwise comparison is bounded by `user_id` — O(m²) per user, not O(n²) global. For clusters of size ≥ 3, `llm_verify` (if provided) is called with the combined cluster content — return `False` to reject the cluster. When `llm_verify=None`, all clusters are accepted without verification.

---

#### `workers.evict`

```python
def evict() -> int
```

Move stale memories to `deleted_memories`. Returns the count of rows moved.

Stale: `last_accessed_at IS NULL AND created_at < NOW() - $threshold`. Each move is `INSERT INTO deleted_memories ... ; DELETE FROM memories ...` in a single transaction. `deletion_reason = 'eviction'`. Global sweep (not per-user).

---

#### `workers.summarize`

```python
def summarize(session_id: UUID, llm: Callable[[str], str]) -> str
```

Roll the session's messages into a text summary and write it to `sessions.summary`. Returns the summary string written. `llm` receives the formatted conversation (`"role: content\n..."`) and must return a summary string.

---

#### `workers.dedupe_check`

```python
def dedupe_check(content: str, user_id: UUID) -> bool
```

Return `True` if a near-duplicate of `content` already exists for `user_id`. Synchronous pre-insert similarity probe — reuses the HNSW index with a similarity threshold. Used by the ingest path before `add_memory()`; not a background worker.

---

#### `workers.promote`

```python
def promote(session_id: UUID, llm: Callable[[str], str]) -> list[UUID]
```

Extract facts from a closed session's messages and write them as new memories. Returns the ids of the memories created. `llm` receives the formatted conversation and must return a newline-separated list of facts — each non-empty line is written as a SEMANTIC memory. Typically called after `end_session()`.

---

## 3. Embedder boundary — `memorysql.embedder`

---

#### `Embedder` (Protocol)

```python
class Embedder(Protocol):
    dim: int
    name: str
    def embed(self, text: str) -> list[float]: ...
```

Structural protocol — any object with these three members satisfies it. `dim` must match the `vector(N)` column type in the migration (currently 1024 for Mistral). `name` is stamped onto `memories.embedding_model` at ingest. No caching inside the production embedder — see `tests/conftest.py` for the test-layer cache.

---

#### `MistralEmbedder`

```python
class MistralEmbedder:
    dim: int = 1024
    name: str = "mistral-embed"

    def __init__(self, api_key: str | None = None) -> None: ...
    def embed(self, text: str) -> list[float]: ...
```

Default implementation. `api_key=None` falls back to `Embedding_Model_API` env var. Install with `pip install memorysql[mistral]`.

---

## 4. Types — `memorysql.types`

These are the parameter and return types used across the public API. All use stdlib types only — no SDK coupling.

| Type | Kind | Description |
|---|---|---|
| `MemoryType` | `str` enum | `SEMANTIC`, `EPISODIC`, `PROCEDURAL`, `OTHER` — mirrors `memory_type` SQL enum |
| `RetrievalMode` | `str` enum | `RECENCY`, `SEMANTIC`, `HYBRID` — selects the retriever |
| `Memory` | frozen dataclass | Full row from `memories` table; returned by `retrieve()` and `turn.context` |
| `Session` | frozen dataclass | Full row from `sessions` table |
| `Message` | frozen dataclass | Full row from `messages` table |

`Memory` fields: `id`, `user_id`, `content`, `memory_type`, `embedding`, `embedding_model`, `created_at`, `last_accessed_at`, `access_count`, `consolidated_into_id`, `consolidated_from_ids`, `confidence`.

---

## 5. Phase 3 decisions made here

Decisions that were open in Phase 2 stubs and are now locked:

| # | Decision | Rationale |
|---|---|---|
| 1 | `retrieve()` returns `list[Memory]` (not `list[dict[str, Any]]`) | `Memory` is typed, frozen, and already defined; `dict` would lose type safety at the most critical boundary |
| 2 | `_Turn.context` is `list[Memory]` (not `list[dict]`) | Same rationale; consistent with `retrieve()` |
| 3 | `touch()` also increments `access_count` | The count is a frequency signal; not incrementing it on touch is a silent bug — a touched memory should show up in access statistics |
| 4 | `semantic_weight + recency_weight` need not sum to 1.0 | Linear combination, not a probability distribution; enforcing sum = 1 would break callers who want to emphasise one signal without knowing the other |
