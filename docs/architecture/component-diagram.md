# MemorySQL — Component / Architecture Diagram

> Iteration 2 — 2026-05-03. Source of truth for architectural intent: `agent-memory-postgres-plan.md` Sections 1, 1.5, 2, 4, 5, 6, 7, 13.
>
> Three sub-diagrams are presented to avoid arrow clutter on a single canvas:
> 1. **v1 Core** — the four primitives (storage + recency + semantic + hybrid retrieval), the public API surface (including `memory.touch` and `memory.end_session`), the embedder boundary, and Postgres + pgvector. Embedder cache is **test-layer only** — production embedder calls are not cached.
> 2. **v1.5 Extensions** — the five v1.5 capabilities (`consolidate / evict / summarize / dedupe_check / promote`) exposed as **plain callable functions** off the public API surface. No scheduling infrastructure (cron / LISTEN-NOTIFY / pg_cron) is part of v1.5; that is named as a future improvement in the iteration log.
> 3. **Coordinator + scratchpad.md** — the coordinator agent uses a single plain-text scratchpad file, **not** Postgres. (Iter 2 reversal of the iter 1 "separate Postgres instance" design — the coordinator runs during the build, so it cannot dogfood a library that does not yet exist.)
>
> v2 features (Section 15) are annotated as named slot-in points in Diagram 2 so the design accommodates them without later restructuring.

---

## Legend

- **Solid box** = v1 core component (built in Phase 4).
- **Dashed box** = v1.5 deferred component (named, not built in v1).
- **Dotted box** = v2 slot-in point (named, not built in v1.5 — schema and module boundaries already make room).
- **Bold border / blue fill** = external system the user owns (zero coupling on our side).
- Arrow direction = call / write direction. Bidirectional arrows are split for clarity.

---

## 1. v1 Core — public API, retrieval paths, embedder boundary, Postgres

```mermaid
flowchart TB
    subgraph EXT["External — user owns this (Pattern A, Section 1.5)"]
        direction TB
        UserApp["User application code"]
        UserSDK["User's LLM SDK<br/>(OpenAI / Anthropic / LangChain /<br/>LlamaIndex / Mistral / Bedrock / Ollama / LiteLLM)"]
        UserApp -->|"chat.completions.create(...)"| UserSDK
    end

    subgraph API["Public API surface (memorysql.api)"]
        direction TB
        AddMessage["add_message(session_id, role, content)"]
        AddMemory["add_memory(user_id, content, memory_type, ...)"]
        Retrieve["retrieve(query, user_id, mode, top_k,<br/>semantic_weight=0.7, recency_weight=0.3)<br/>mode in {recency, semantic, hybrid}"]
        Touch["touch(memory_id)<br/>sets memories.last_accessed_at = NOW()"]
        EndSession["end_session(session_id)<br/>sets sessions.ended_at = NOW()"]
        TurnCM["memory.turn(session_id, user_id, user_message)<br/>context manager: retrieve on enter, write on exit"]
    end

    subgraph EMB["Embedder boundary (memorysql.embedder)"]
        direction TB
        EmbedderProto["Embedder Protocol<br/>embed(text: str) -> list[float]<br/>dim: int<br/>name: str (e.g. 'mistral-embed')"]
        MistralImpl["MistralEmbedder (default)<br/>mistral-embed, dim=1024"]
        OtherImpl["User-supplied implementation<br/>(OpenAI / Cohere / sentence-transformers / ...)"]
        EmbedderProto -. implements .- MistralImpl
        EmbedderProto -. implements .- OtherImpl
    end

    subgraph CORE["Core services (memorysql.core)"]
        direction TB
        IngestSvc["Ingest service<br/>writes sessions / messages / memories<br/>stamps embedding_model on every memory"]
        RecencySvc["Recency retriever<br/>B-tree on (session_id, created_at DESC)"]
        SemanticSvc["Semantic retriever<br/>HNSW over memories.embedding<br/>cosine distance"]
        HybridSvc["Hybrid retriever<br/>HNSW over-fetch (LIMIT 50)<br/>then SQL CTE re-rank (LIMIT 5)<br/>weights tunable via retrieve() params"]
    end

    subgraph DB["Application Postgres + pgvector (single DB)"]
        direction TB
        SessionsT[("sessions")]
        MessagesT[("messages")]
        MemoriesT[("memories<br/>vector(1024) + HNSW<br/>+ embedding_model")]
        DeletedT[("deleted_memories<br/>(audit table)")]
    end

    %% External --> API (Pattern A: user calls our operations around their SDK call)
    UserApp -->|"retrieve(...)"| Retrieve
    UserApp -->|"add_message(...)"| AddMessage
    UserApp -->|"add_memory(...)"| AddMemory
    UserApp -->|"touch(memory_id)"| Touch
    UserApp -->|"end_session(session_id)"| EndSession
    UserApp -->|"with memory.turn(...)"| TurnCM

    %% Convenience wrapper composes the primitives
    TurnCM --> Retrieve
    TurnCM --> AddMessage

    %% API --> Core
    AddMessage --> IngestSvc
    AddMemory --> IngestSvc
    Retrieve -->|"mode=recency"| RecencySvc
    Retrieve -->|"mode=semantic"| SemanticSvc
    Retrieve -->|"mode=hybrid"| HybridSvc

    %% Touch / end_session write directly to DB (no retrieval logic involved)
    Touch -->|"UPDATE memories SET last_accessed_at=NOW()"| MemoriesT
    EndSession -->|"UPDATE sessions SET ended_at=NOW()"| SessionsT

    %% Embedding is needed for write (memories) and for query (semantic/hybrid)
    AddMemory -.->|"embed(content) — uncached"| EmbedderProto
    SemanticSvc -.->|"embed(query) — uncached"| EmbedderProto
    HybridSvc -.->|"embed(query) — uncached"| EmbedderProto

    %% Core --> DB
    IngestSvc -->|"INSERT sessions"| SessionsT
    IngestSvc -->|"INSERT messages"| MessagesT
    IngestSvc -->|"INSERT memories<br/>(populates embedding_model)"| MemoriesT
    RecencySvc -->|"SELECT ... ORDER BY created_at DESC"| MessagesT
    SemanticSvc -->|"ORDER BY embedding <=> $1"| MemoriesT
    HybridSvc -->|"WITH candidates AS (HNSW) ..."| MemoriesT

    %% Styling
    classDef ext fill:#cfe2ff,stroke:#0d6efd,stroke-width:2px,color:#000
    classDef api fill:#fff,stroke:#198754,stroke-width:2px,color:#000
    classDef core fill:#fff,stroke:#000,stroke-width:1.5px,color:#000
    classDef db fill:#f3e8ff,stroke:#6f42c1,stroke-width:2px,color:#000
    classDef emb fill:#fff3cd,stroke:#fd7e14,stroke-width:1.5px,color:#000

    class UserApp,UserSDK ext
    class AddMessage,AddMemory,Retrieve,Touch,EndSession,TurnCM api
    class IngestSvc,RecencySvc,SemanticSvc,HybridSvc core
    class SessionsT,MessagesT,MemoriesT,DeletedT db
    class EmbedderProto,MistralImpl,OtherImpl emb
```

### Reading this diagram

- The **External** box is everything the user owns. The memory layer never imports from any LLM SDK. The user calls `retrieve` before their SDK call and `add_message` after — Pattern A.
- The **Embedder boundary** shows `Embedder` is a Protocol; `MistralEmbedder` is the default implementation; `OtherImpl` is the swap path (any user-supplied class with `embed()`, `dim`, `name`). **No production cache** sits inside the boundary — real user queries do not repeat in production, so caching there was speculative optimisation. The `lru_cache` shim from iter 1 is removed; caching now lives at the **test layer only** (test fixture wraps the real embedder so repeated test inputs do not re-hit the API). See plan §4.
- The Embedder Protocol now also exposes a `name` attribute (e.g. `"mistral-embed"`) which the Ingest service stamps onto every new `memories` row in the `embedding_model` column. This lets a future re-embed migration script detect mismatches between the configured embedder and stored embeddings (named as a future improvement in the iteration log).
- **Hybrid retrieval** explicitly shows the over-fetch (HNSW pulls 50 candidates by pure semantic distance) followed by SQL CTE re-rank (final LIMIT 5 with weighted score). Weights are now **public parameters on `retrieve()`** with documented defaults (`semantic_weight=0.7`, `recency_weight=0.3`) — tunable per call without config gymnastics.
- **`memory.touch(memory_id)`** is the **only** path that updates `last_accessed_at`. The column starts NULL on insert; it stays NULL until the user explicitly calls `touch()`. Eviction targets memories where `last_accessed_at IS NULL AND created_at < NOW() - INTERVAL 'X days'` — see iteration log for the once-touched-forever implication carried into iter 3.
- **`memory.end_session(session_id)`** is the explicit lifecycle hook. No idle-timeout auto-detection in v1; that is named as a future improvement.
- **`deleted_memories`** is the audit table for evicted/removed rows. It does not appear in any v1 read path; it exists in the storage subgraph because Diagram 2's eviction worker writes to it.

---

## 2. v1.5 Extensions — workers as plain callable functions

> All five v1.5 capabilities are exposed as **plain functions** on the public API surface. They run when called. **No scheduling infrastructure** (cron, pg_cron, LISTEN/NOTIFY, message broker, Celery, Redis) is part of v1.5 — that is named as a future improvement. A user (or later, a scheduler we have not built) calls these like any other public API method.

```mermaid
flowchart TB
    subgraph API15["v1.5 public API extensions (callable functions)"]
        direction TB
        Consolidate["consolidate(user_id)<br/>clusters near-duplicate episodics<br/>per user_id (O(m²) scoped)<br/>writes new semantic memories"]
        Evict["evict()<br/>LRU + Ebbinghaus<br/>scans last_accessed_at IS NULL<br/>AND created_at < NOW() - $interval<br/>moves rows to deleted_memories"]
        Summarize["summarize(session_id)<br/>rolls long session into sessions.summary"]
        DedupeCheck["dedupe_check(content, user_id)<br/>pre-insert similarity check<br/>(invoked by ingest path)"]
        Promote["promote(session_id)<br/>session-end LLM extraction<br/>messages -> memories"]
    end

    subgraph V15LLM["v1.5 LLM verifier (user-supplied SDK call)"]
        VerifyLLM["LLM verification call<br/>'do these express the same claim?'<br/>(invoked by consolidate() only,<br/>still no SDK coupling — user injects callable)"]
    end

    subgraph DB["Application Postgres + pgvector (same DB as v1)"]
        direction TB
        SessionsT2[("sessions")]
        MessagesT2[("messages")]
        MemoriesT2[("memories")]
        DeletedT2[("deleted_memories")]
    end

    subgraph V2["v2 slot-in points (DEFERRED — Section 15)"]
        direction TB
        FailureDriven["Failure-driven memory hook<br/>(reads correction signals, writes procedural memories<br/>— slots into promote() pipeline)"]
        MultiTenant["Multi-tenant isolation<br/>(adds tenant_id column to all tables<br/>+ row-level security policies — no restructure needed)"]
        ExportImport["Memory export / import<br/>(new public-API surface; reuses ingest service<br/>for import, adds dump-by-user_id reader)"]
    end

    %% Functions read/write Postgres
    Consolidate -->|"SELECT episodics WHERE user_id=$1<br/>cosine sim > 0.85"| MemoriesT2
    Consolidate -->|"INSERT semantic + UPDATE consolidated_into_id"| MemoriesT2
    Consolidate -.->|"verify cluster (size>=3)"| VerifyLLM

    Evict -->|"INSERT INTO deleted_memories ...<br/>DELETE FROM memories ...<br/>(single transaction)"| MemoriesT2
    Evict -->|"audit row written"| DeletedT2

    Summarize -->|"SELECT messages by session_id"| MessagesT2
    Summarize -->|"UPDATE sessions.summary"| SessionsT2
    DedupeCheck -->|"pre-insert: cosine sim > threshold?"| MemoriesT2
    Promote -->|"SELECT messages at session end"| MessagesT2
    Promote -->|"INSERT new memories"| MemoriesT2

    %% v2 slot-in arrows (dotted) - shows where they hook in WITHOUT restructure
    FailureDriven -. extends .-> Promote
    MultiTenant -. adds column to .-> MemoriesT2
    ExportImport -. reuses .-> MemoriesT2

    classDef deferred fill:#fff,stroke:#dc3545,stroke-width:2px,stroke-dasharray:5 5,color:#000
    classDef v2slot fill:#fff,stroke:#6c757d,stroke-width:1.5px,stroke-dasharray:2 2,color:#666
    classDef db fill:#f3e8ff,stroke:#6f42c1,stroke-width:2px,color:#000
    classDef ext fill:#cfe2ff,stroke:#0d6efd,stroke-width:2px,color:#000

    class Consolidate,Evict,Summarize,DedupeCheck,Promote deferred
    class FailureDriven,MultiTenant,ExportImport v2slot
    class SessionsT2,MessagesT2,MemoriesT2,DeletedT2 db
    class VerifyLLM ext
```

### Why these are deferred but **not** restructuring risks

Section 5's `memories` columns plus the new `deleted_memories` audit table already accommodate every v1.5 function:

- **`consolidate()`** uses `consolidated_into_id`, `consolidated_from_ids`, `confidence`, `memory_type`.
- **`evict()`** uses `last_accessed_at`, `created_at`; writes audit rows to `deleted_memories` with `deletion_reason='eviction'`.
- **`dedupe_check()`** uses the existing HNSW index — same query as semantic retrieval, just a similarity threshold check at write time.
- **`summarize()`** uses `sessions.summary` (already in the table sketch).
- **`promote()`** uses the same `add_memory` write path as the user does directly — no new infrastructure.

The v2 slot-in points add columns or new public-API methods, but the existing module boundaries (ingest service / retrieval services / embedder protocol / v1.5 functions) absorb them. None requires a schema redesign or component refactor.

### Invocation surface (iter 2 resolution)

Workers in iter 1 had a mock LISTEN/NOTIFY + cron transport layer. That has been **removed**. The five capabilities are exposed as **plain function calls** with no built-in scheduler:

- **`consolidate(user_id)`** — invoked explicitly (e.g. by Demo 2 Act 2).
- **`evict()`** — invoked explicitly when a maintenance pass is desired.
- **`summarize(session_id)`** — invoked explicitly after a session ends.
- **`dedupe_check(content, user_id)`** — invoked synchronously by the ingest path before insert (in-process, not a separate worker).
- **`promote(session_id)`** — invoked explicitly after a session ends.

Auto-scheduling (cron, pg_cron, LISTEN/NOTIFY) is a **future improvement** named in the iteration log, not a v1.5 deliverable. This keeps v1.5 honest: the capabilities are the work; how often they run is a deployment concern the user can solve any way they like (a `make consolidate` target, a systemd timer, a CI job, an external scheduler — none of those need to be built by us).

---

## 3. Coordinator agent — `scratchpad.md`, NOT Postgres

> **Reversal of iter 1.** The previous design had the coordinator running on its own Postgres instance ("eats own dogfood"). That fails the chicken-and-egg test: the coordinator runs *during the build of MemorySQL*, so it cannot use a library that does not exist yet. Iter 2 replaces the entire coordinator-Postgres path with a plain `scratchpad.md` file the coordinator reads and writes freely. No Postgres in this diagram. No second database. No pgvector. The system has exactly **one** Postgres database (Diagrams 1 and 2).

```mermaid
flowchart LR
    subgraph BUILD["Phase 4 build agents"]
        direction TB
        BA1["Build agent A<br/>(e.g., schema/migrations)"]
        BA2["Build agent B<br/>(e.g., retrieval services)"]
        BA3["Build agent C<br/>(e.g., embedder + tests)"]
    end

    subgraph COORD["Coordinator agent"]
        direction TB
        CoordCore["Coordinator system prompt<br/>(supervisor / mentor / decision-maker)"]
        CoordTools["Mock dispatch tools<br/>assign_task / request_status / escalate_blocker<br/>(real tools, logged)"]
        CoordCore --> CoordTools
    end

    Scratch[("coordinator/scratchpad.md<br/>plain-text file<br/>(status, blockers, decisions, learnings)")]

    %% Coordinator reads & writes the scratchpad freely
    CoordCore -->|"read on each turn"| Scratch
    CoordCore -->|"write notes / decisions"| Scratch

    %% Build agents communicate via dispatch tools
    BA1 -->|"status / blockers via dispatch tools"| CoordTools
    BA2 -->|"status / blockers via dispatch tools"| CoordTools
    BA3 -->|"status / blockers via dispatch tools"| CoordTools
    CoordTools -->|"assign_task(...)"| BA1
    CoordTools -->|"assign_task(...)"| BA2
    CoordTools -->|"assign_task(...)"| BA3

    %% Build agents update the scratchpad as they work
    BA1 -.->|"append progress notes"| Scratch
    BA2 -.->|"append progress notes"| Scratch
    BA3 -.->|"append progress notes"| Scratch

    classDef agent fill:#fff,stroke:#000,stroke-width:1.5px
    classDef file fill:#fff3cd,stroke:#fd7e14,stroke-width:2px,color:#000

    class BA1,BA2,BA3,CoordCore,CoordTools agent
    class Scratch file
```

### Why a scratchpad file beats every Postgres-based alternative for this role

- **No chicken-and-egg.** The coordinator must work *before* the library it would otherwise dogfood exists. A flat file works on day zero with zero infrastructure.
- **Zero ceremony.** No second `CREATE DATABASE`, no migrations for a coordinator-only schema, no dual-database confusion in `docker-compose.yml`. The compose stack now hosts exactly one Postgres database (the application's).
- **Build-agent-friendly.** Build agents can append their own progress notes with a one-line file write — no library, no API, no schema. This is exactly the level of formality the role needs.
- **Demo-day separation.** The integration-test value of an internal client is preserved by Demo 1 and Demo 2 (Section 9), which exercise the real public API after the build is done. The coordinator doesn't need to be that integration test.

The iter 1 "two databases in one container" comparison is removed entirely — there is no longer a coordinator database, so the schemas-vs-databases-vs-containers trade-off no longer applies.

---

## 4. Where v2 features slot in (Section 15) — restated visually

| v2 feature | Module / table it extends | Slot-in cost |
|---|---|---|
| Failure-driven memory | `promote()` pipeline + `memories.memory_type='procedural'` | New detector module reading correction signals; writes through existing `add_memory`. No schema change. |
| Multi-tenant isolation | All tables (`sessions`, `messages`, `memories`, `deleted_memories`) get `tenant_id UUID NOT NULL` + row-level security | One migration; retrieval services already filter by `user_id`, so adding `tenant_id` to the same composite index is mechanical. |
| Memory export/import | New `export(user_id) -> bytes` and `import(payload)` on the public API | Read path scans `memories` by `user_id`; write path reuses the existing ingest service. No restructure. |

Every v2 feature lands as **additive** code — new modules, new columns, or new API surfaces — not as a refactor. The iteration log records this as the explicit accommodation criterion.

---

## 5. Cross-references to the plan

| Plan section | Realised in this diagram |
|---|---|
| §1.5 Pattern A — zero LLM SDK coupling | The "External — user owns this" subgraph; arrows go only inward |
| §2 Core / extended split | Diagram 1 (v1) vs Diagram 2 (v1.5 deferred) |
| §4 Embedder is pluggable | Embedder Protocol + Mistral default + OtherImpl in Diagram 1 (cache moved to test layer only) |
| §5 Schema / `memories` columns | All present in the ER diagram (companion file) plus `embedding_model` column added in iter 2 |
| §6 Indexes | HNSW used by Semantic + Hybrid; B-trees used by Recency + Eviction + the new `deleted_memories.deleted_at` (companion ER file documents both) |
| §7 Hybrid over-fetch + re-rank | Hybrid retriever block in Diagram 1 with tunable weights |
| §13 Decision 1 (corrected in iter 2) — coordinator scratchpad | Diagram 3 |
| §15 v2 deferred | Slot-in subgraph in Diagram 2 + table in §4 above |
