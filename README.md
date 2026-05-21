# MemorySQL

> A Postgres-based long-term memory layer for AI agents. Your agent saves what it learns and recalls the relevant pieces by meaning, not just the last few messages.

## What it is

MemorySQL is a small library that turns Postgres (with the [pgvector](https://github.com/pgvector/pgvector) extension) into a long-term memory store for an AI agent. It is not there to keep a chat transcript. Its job is to let your agent save what it learns (facts, events, how-to steps), then later get back the pieces that are relevant to what's happening *now*, ranked by meaning rather than by how recent they are.

There are two tiers. **Messages and sessions** hold the raw turns of the current conversation (short-term). **Memories** are the long-term store: each one is embedded as a vector, found again by similarity, merged when it duplicates something already saved, and aged out once it stops being used. Recall by meaning, plus that merging and ageing, is what makes this a memory layer and not a `messages` table you read back in time order.

**Key features:**

- **Short-term memory (chat history).** Each conversation turn is saved as a message in a session, and read back like a chat log: the last *N* turns, newest first.
- **Semantic retrieval.** Long-term memories are stored as embedding vectors and recalled by meaning, the top *K* nearest by cosine similarity over an HNSW index, so a query returns what is *relevant*, not just what is *recent*.
- **Recency and hybrid retrieval.** Retrieve purely by recency, purely by similarity, or a hybrid that blends both (a pre-tuned `0.7 * semantic + 0.3 * recency` weighting) when you want relevance anchored to the current conversation.
- **Consolidation.** A background pass finds near-duplicate or closely related memories, merges them into one canonical memory, and raises its confidence, so the store does not fill up with restatements of the same fact.
- **Eviction and aging.** Reading a memory marks it as used (`touch`); a background sweep then ages out memories that are never used, moving stale, untouched ones to an audit table instead of hard-deleting them, so you keep a record of what was pruned.

The six public operations cover the whole loop:

- **`add_memory`**: save a long-term fact / event / procedure (embedded as it goes in)
- **`retrieve`**: get the most relevant memories for a query, by vector similarity
- **`consolidate`**: merge duplicate or related memories into one
- **`touch`**: mark a memory as used, which feeds ageing and eviction
- **`add_message`**: add a turn to the short-term conversation buffer
- **`end_session`**: close a conversation thread

For most users, plug-and-play is all you need: install it, point it at a Postgres, and it works. Every layer is customisable if your use case demands it. You can swap the embedder, tune the retrieval weights, or adjust the consolidation policy, but none of it is required upfront.

## Install / quickstart

**Prerequisites:** Postgres 15+ with [pgvector](https://github.com/pgvector/pgvector) installed, and a Mistral API key (or any embedder you supply). Create a `.env` file with:

```
MEMORYSQL_TEST_DSN=postgresql://memorysql:memorysql@localhost:5433/memorysql
Embedding_Model_API=your-mistral-key
```

**Install:**

```bash
git clone <repo-url>
cd MemorySQL
pip install -e .
```

**Run the migration to create the schema:**

```bash
psql "$MEMORYSQL_TEST_DSN" -f schema/0001_initial.sql
```

**Verify it works, run the smallest demo:**

```bash
python demos/core/demo1_conversational.py
```

You should see a memory written, retrieved, and printed back. See [Running the demos](#running-the-demos) for the other three demos (chat loops, consolidation, OAuth).

### Use it in your own agent

After `memory.configure(...)` runs at startup, the agent loop is three calls:

```python
import memory
from memory.embedding import MistralEmbedder

memory.configure(
    dsn="postgresql://user:password@localhost/mydb",
    embedder=MistralEmbedder(api_key="your-mistral-key"),
)

# Before your LLM call, fetch relevant context:
memories = memory.retrieve(user_message, user_id, top_k=5)
context = "\n".join(m.content for m in memories)

# Your LLM call (any SDK: OpenAI, Anthropic, Mistral, ...):
reply = your_llm_call(user_message, system_context=context)

# After the LLM call, record the turn:
memory.add_message(session_id, "user", user_message)
memory.add_message(session_id, "assistant", reply)
```

The three calls above are the hot path. The rest of the API surface covers the lifecycle:

- **Explicit writes:** `memory.add_memory(user_id, content, memory_type)` to add a fact, event, or procedure directly (instead of waiting for extraction).
- **Mark useful:** `memory.touch(memory_id)` when a retrieved memory actually gets used, which protects it from later eviction.
- **Close the conversation:** `memory.end_session(session_id)` when the chat ends. Enables session-end summarisation and promotion.
- **Background lifecycle workers:** `workers.consolidate(user_id)` merges near-duplicate episodics into one semantic memory; `workers.evict()` moves stale, never-touched memories to the audit table; `workers.summarize(session_id, llm)` rolls long sessions into a summary; `workers.dedupe_check(content, user_id)` is a near-duplicate probe to call before `add_memory`; `workers.extract_memories(session_id, llm)` distils the closed conversation into durable memories.

That's the whole integration. See [Using with your SDK](#using-with-your-sdk) for OpenAI/Anthropic examples with the `turn()` context manager, and [Adding to an existing app](#adding-to-an-existing-app) for a full step-by-step walkthrough (user ID mapping, session lifecycle, memory extraction).

## The problem it solves

AI agents forget. A conversation fits inside one session's context window; the next session starts blank. You can paper over this with longer contexts or hand-rolled prompt-stuffing, but neither survives a real product. Eventually you need a place to *put* facts, events, and learned procedures, and a principled way to fetch the right ones back.

The existing options ask you to commit to a stack: LangChain memory, Letta's tiered OS-style architecture, Mem0, Zep. They are good systems, but each one is a framework with opinions. MemorySQL takes a smaller bet: the durable, queryable, indexed datastore most teams already run is Postgres. Add `pgvector`, a thoughtful schema, and a clean retrieval API, and you have a memory layer that is boring in the right way: easy to inspect with `psql`, easy to back up, easy to reason about.

## How it works

### Operations, not wrappers

The memory layer has zero dependency on any LLM SDK. You own your LLM call. MemorySQL exposes six public operations (`add_message`, `add_memory`, `retrieve`, `consolidate`, `touch`, `end_session`) and you wire them around whichever SDK you already use. The first four are the read/write workhorses; `touch(memory_id)` explicitly marks a memory as useful (which affects what eviction can sweep later); `end_session(session_id)` explicitly closes a session (which lets session-end summarisation and promotion fire). Operations are *what you call*; they are distinct from the **four retrieval primitives** (storage, recency, semantic, hybrid) described further down. Those are *retrieval modes* you select via `retrieve(mode=...)`, not separate methods.

```python
relevant = memory.retrieve(query=user_message, user_id="sam", top_k=5)
response = client.chat.completions.create(...)   # your SDK, your call
memory.add_message(session_id=..., role="user", content=user_message)
memory.add_message(session_id=..., role="assistant", content=response_text)
```

This is the shape that LangGraph Store, Mem0 OSS, and Zep all converged on after the field tried SDK-specific wrappers and found them unmaintainable. It matches Anthropic's Memory tool design and Letta's self-editing tiers. The convergence is on operations, not wrappers, giving you the developer control over *when* memory is read and written.

A `memory.turn(...)` context manager is provided for users who prefer one-liner ergonomics; it composes the same primitives.

### Defaults you don't need to think about

The defaults are real choices, not placeholders, and they are tuned for a sensible first run:

- **Embeddings.** Mistral's embedding API by default: competitive quality, predictable cost, easy to sign up.
- **Vector index.** HNSW with parameters chosen for high recall on the typical conversational-memory size range (thousands to low millions of memories per user).
- **Retrieval modes.** Recency, semantic, and hybrid all work without configuration. Hybrid weights are pre-tuned to the `0.7 * semantic + 0.3 * recency` mix that matches Zep's reported sweet spot for conversational memory.
- **Schema.** Three live tables (`sessions`, `messages`, `memories`) plus a `deleted_memories` audit table, and the indexes that back the four retrieval primitives, all created by a single migration.
- **Eviction.** Old, never-touched memories move to the `deleted_memories` audit table rather than being hard-deleted, giving operational visibility into what got pruned with no soft-delete clutter on the main table's hot retrieval paths.

You can override any of these. But dont have to.

### Bring your own embedder

MemorySQL ships with a Mistral default but does not depend on any particular provider. The embedder is a Protocol: implement `embed(text) -> list[float]` and a `dim: int` attribute, and MemorySQL uses it. Drop in OpenAI, Cohere, sentence-transformers, an on-prem Ollama instance, or your own. Pick the embedder that fits your constraints (cost, provider relationship, on-prem requirement, quality on your domain) and that is your model for that database.

One thing to know: a database is built around a specific embedder. The vectors live in that model's vector space, so once the database has memories in it, you stay on the embedder it was built with. That is how vector embeddings work everywhere. It isn't a MemorySQL constraint, just a property of the technology worth naming once.

### Four retrieval primitives

MemorySQL ships four ways to ask "what's relevant?":

- **Storage:** durable persistence of messages and memories. Round-trip integrity is guaranteed; everything you write comes back exactly as it went in.
- **Recency retrieval:** the last *N* messages from a session, in reverse-chronological order, served by a composite B-tree index.
- **Semantic retrieval:** top-*K* memories by vector similarity, served by an HNSW index over embeddings. HNSW gives you `O(log n)` lookup with high recall, no rebuilds.
- **Hybrid retrieval:** recency-weighted semantic search. Implemented as an HNSW over-fetch followed by an SQL re-rank in a CTE, because the naive single-`ORDER BY` approach can't use the vector index.

### Three memory types

Memories are tagged with one of three types, used to filter retrieval and to apply different lifecycle policies:

- **Semantic:** facts and preferences. *"User prefers Python over JavaScript."*
- **Episodic:** events with timestamps, including failures. *"On 2026-04-30, opening scanned PDFs with `pdfplumber.extract_text()` returned garbled output; switched to `pdf2image` + OCR and it worked."*
- **Procedural:** recurring patterns and learned workflows. *"Always show SQL before executing it."*

The episodic case earns its keep on the failure path: without a record of past mistakes, an agent will try the same wrong tool on the same wrong input forever. With episodic memory, retrieval can surface "I've seen this shape fail before" before the agent makes the call.

The three-type taxonomy follows Tulving (1972) as imported into AI agents through the CoALA framework, used here as organising vocabulary for retrieval and lifecycle policies, not a cognitive claim.

### Dynamic memory retrieval

Procedural preferences are preloaded into the system prompt once at session start and stay constant for the session. Semantic and episodic memories are not injected upfront. Instead, the model fetches them on demand via a `recall_memory` tool call whenever it decides prior context is relevant.

This means the model only pulls memory when it genuinely needs it (the user references prior context, asks something personal, is about to pick a tool for a failure-prone task), rather than padding every prompt with retrieved context that may not be relevant. Retrieval decisions are logged to stdout so you can see exactly what the model fetched and why.

## Architecture

Two diagrams capture the design:

- [`docs/architecture/component-diagram.md`](docs/architecture/component-diagram.md): the components: public API, embedder boundary, retrieval services, and the v1.5 background workers (consolidation, eviction, summarisation, deduplication, promotion).
- [`docs/architecture/er-diagram.md`](docs/architecture/er-diagram.md): the schema: four tables (`sessions`, `messages`, `memories`, and `deleted_memories`), the columns that support v1.5 features, and every index with a one-line justification.

## Roadmap

**v1 core (shipped).** The four retrieval primitives (storage, recency, semantic, hybrid) over a single-instance Postgres + pgvector. Mistral embeddings by default, any embedder you bring via the Protocol. Real-data tests against a real Postgres and a real embedding API.

**v1.5 management features (shipped).** The five lifecycle features that turn a memory store into a memory *system*: promotion (session-end extraction of facts from messages), consolidation (clustering near-duplicate episodics into a high-confidence semantic memory), summarisation (rolling long sessions into a `sessions.summary` field), eviction (LRU-based removal of stale memories), and deduplication (write-time check against existing embeddings). All five workers are shipped as plain callable functions.

**v2 deferred (named, not built).** Failure-driven memory, memory-injection security hardening, multi-tenant isolation via row-level security, and memory export/import. These are deliberate deferrals for future.

## Status

v1 and v1.5 are complete and fully tested. The library ships six public operations, five lifecycle workers, and a full automated test suite covering every operation against a real Postgres + pgvector instance. The design history is in [`docs/architecture/iteration-log.md`](docs/architecture/iteration-log.md).

## Running the demos

Four runnable demos are in `demos/`. All require a running Postgres + pgvector instance and a Mistral API key in your `.env`:

```
MEMORYSQL_TEST_DSN=postgresql://memorysql:memorysql@localhost:5433/memorysql
Embedding_Model_API=your-mistral-key
```

**`chat_memory.py`:** Cross-session memory with automatic extraction. Run it twice: the second session starts knowing who you are.

```bash
python demos/chat/chat_memory.py
```

Commands: `/memories`, `/clear`, `/quit`

**`login_chat.py`:** Same as above but with GitHub OAuth for real user identity. Requires `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, `GITHUB_CALLBACK_URL`, `SESSION_SECRET`.

```bash
python demos/chat/login_chat.py
```

Commands: `/memories`, `/remember <text>`, `/clear`, `/quit`

**`demo1_conversational.py`:** Minimal API usage: configure, store, retrieve in one script.

```bash
python demos/core/demo1_conversational.py
```

**`demo2_consolidation.py`:** Shows `workers.consolidate()` merging near-duplicate episodic memories into a semantic memory.

```bash
python demos/core/demo2_consolidation.py
```

## Building your own chat integration

`demos/chat/chat_helpers.py` is a standalone helper module for building memory-enabled Mistral chat loops. Import it directly (run from the `demos/chat/` directory, or add it to your path):

```python
from chat_helpers import (
    load_dotenv,
    load_procedural_context,
    build_system_prompt,
    run_chat_turn,
    clear_memories,
    RECALL_TOOL,
    RecallFn,
)
```

The key abstraction is `RecallFn = Callable[[str, int], list[Memory]]`. Wrap your retrieval in a lambda:

```python
# Using the direct API
recall_fn = lambda q, k: memory.retrieve(q, user_id, mode=RetrievalMode.HYBRID, top_k=k)

# Using ScopedMemory (auth layer)
recall_fn = lambda q, k: scoped.retrieve(q, mode=RetrievalMode.HYBRID, top_k=k)
```

Then build your chat loop:

```python
import memory
from memory.embedding import MistralEmbedder
from memory.types import RetrievalMode
from chat_helpers import (
    load_procedural_context, build_system_prompt, run_chat_turn
)
from mistralai import Mistral
from uuid import uuid4

memory.configure(dsn=DSN, embedder=MistralEmbedder(api_key=MISTRAL_KEY))
client = Mistral(api_key=MISTRAL_KEY)
user_id = uuid4()

# Load procedural preferences once - they go in the system prompt
recency_fn = lambda k: memory.retrieve("", user_id, mode=RetrievalMode.RECENCY, top_k=k)
procedural = load_procedural_context(recency_fn)
system_prompt = build_system_prompt(procedural)

# Per-turn recall fn - semantic + episodic, fetched by the model on demand
recall_fn = lambda q, k: memory.retrieve(q, user_id, mode=RetrievalMode.HYBRID, top_k=k)

conversation = []
turn_num = 0

while True:
    user_input = input("You: ").strip()
    turn_num += 1
    conversation.append({"role": "user", "content": user_input})
    messages = [{"role": "system", "content": system_prompt}] + conversation
    reply = run_chat_turn(client, messages, recall_fn, "mistral-small-latest", turn_num)
    conversation.append({"role": "assistant", "content": reply})
    print(f"AI: {reply}")
```

## Using with your SDK

MemorySQL has zero dependency on any LLM SDK. You wire it around whichever SDK you already use. The `turn()` context manager is the one-liner path; the six operations let you wire memory explicitly.

### OpenAI

```python
from openai import OpenAI
import memory
from uuid import uuid4

client = OpenAI()
user_id, session_id = uuid4(), uuid4()

with memory.turn(session_id, user_id, user_message) as turn:
    context = "\n".join(m.content for m in turn.context)
    response = client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": f"Relevant memories:\n{context}"},
            {"role": "user", "content": user_message},
        ],
    )
    turn.record_assistant_response(response.choices[0].message.content)
```

### Anthropic

```python
import anthropic
import memory
from uuid import uuid4

client = anthropic.Anthropic()
user_id, session_id = uuid4(), uuid4()

with memory.turn(session_id, user_id, user_message) as turn:
    context = "\n".join(m.content for m in turn.context)
    response = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=1024,
        system=f"Relevant memories:\n{context}",
        messages=[{"role": "user", "content": user_message}],
    )
    turn.record_assistant_response(response.content[0].text)
```

### Without the context manager (explicit wiring)

```python
memory.add_message(session_id, "user", user_message)
memories = memory.retrieve(user_message, user_id, top_k=5)
context = "\n".join(m.content for m in memories)
# ... make your LLM call with context ...
memory.add_message(session_id, "assistant", assistant_response)
```

## Adding to an existing app

Two questions before you start:

**Do you need a new Postgres?** No. The memory tables sit comfortably in your existing application database. Run one migration file against it and you're done.

**Do you need the auth layer?** Only if MemorySQL is handling your login flow (GitHub OAuth + JWT sessions). If your app already authenticates users, skip it. Pass your existing user IDs directly and MemorySQL never touches auth.

### Step 1: Install

```bash
pip install memorysql          # core only - bring your own embedder
pip install memorysql[mistral] # includes the Mistral embedder
```

### Step 2: Run the migration once

Against your existing application database:

```bash
psql "$DATABASE_URL" -f schema/0001_initial.sql
```

This creates four tables (`sessions`, `messages`, `memories`, `deleted_memories`) and their indexes. Nothing else in your schema is touched.

### Step 3: Configure at app startup

Call `memory.configure()` once when the process starts, not on every request. In FastAPI:

```python
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
import memory
from memory.embedding import MistralEmbedder

@asynccontextmanager
async def lifespan(app: FastAPI):
    memory.configure(
        dsn=os.environ["DATABASE_URL"],
        embedder=MistralEmbedder(api_key=os.environ["MISTRAL_KEY"]),
    )
    yield

app = FastAPI(lifespan=lifespan)
```

In a plain script or worker, call it at the top of `main()`.

### Step 4: Map your existing user IDs

MemorySQL uses UUIDs. If your users already have UUID primary keys, use them directly. If they have integer or string IDs, generate a deterministic UUID once and it will be stable across restarts:

```python
import uuid

def user_uuid(user_id: int | str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"user:{user_id}")
```

The same `user_id` always produces the same UUID, with no migration of your user table needed.

### Step 5: Wire three lines into your chat handler

A `session_id` is one conversation thread, not one HTTP request. Create it when the user opens a new chat and reuse it for every turn in that conversation.

```python
import memory
from memory.types import RetrievalMode

# Before your LLM call - fetch relevant context:
memories = memory.retrieve(user_message, user_uuid(current_user.id), top_k=5)
context = "\n".join(m.content for m in memories)

# Your existing LLM call - pass context however your app already does it:
reply = your_llm_call(user_message, system_context=context)

# After the LLM call - record the turn:
memory.add_message(session_id, "user", user_message)
memory.add_message(session_id, "assistant", reply)
```

If you prefer a one-liner, the `turn()` context manager wraps the same three operations. See the [OpenAI and Anthropic examples](#using-with-your-sdk) above.

### Step 6: Close sessions and extract memories

Call `memory.end_session(session_id)` when a conversation ends (user closes the chat, idle timeout fires, explicit logout). This stamps `ended_at` on the session, which the lifecycle workers use to know the conversation is complete.

Optionally run `workers.extract_memories()` at session end to distil the conversation into durable long-term memories, which future sessions can retrieve:

```python
from memory import workers

memory.end_session(session_id)

# Pass a callable that wraps your existing LLM - no new dependency:
llm = lambda prompt: your_llm_call(prompt)
new_memory_ids = workers.extract_memories(session_id, llm)
```

---

## Authentication layer (auth)

`auth` is the security layer that turns single-user `memory` into a safely multi-user library. It adds GitHub OAuth login, signed JWT session tokens, a `users` / `external_identities` schema, and `ScopedMemory`, a context-binding wrapper that pre-scopes every memory call to one verified `User` so cross-user data leakage is structurally impossible at the database layer.

Install the auth layer alongside your preferred framework helper:

```bash
pip install memorysql[auth-fastapi]
# or
pip install memorysql[auth-flask]
```

Verify it works:

```bash
python -c "from auth import providers, ScopedMemory, User; print('OK')"
```

```bash
uv run pytest tests/test_memoryauth_security.py -v -k "no_secret or frozen or state_mismatch or roundtrip"
```

```python
import os
os.environ["SESSION_SECRET"] = "test-secret-not-real-padded-to-32b"
from uuid import uuid4
from auth import providers
user_id = uuid4()
token = providers.create_session_token(user_id)
claims = providers.verify_session_token(token)
assert claims["sub"] == str(user_id)
print("JWT roundtrip OK")
```

For wiring details see [`docs/INTEGRATION.md`](docs/INTEGRATION.md); for the security-test argument see [`docs/VALIDATION.md`](docs/VALIDATION.md).

## About this project

MemorySQL is a personal growth project. The goal was to gain hands-on SQL experience in the context of AI agents, specifically how far a relational database with the right schema and indexes can go as the long-term memory layer for an LLM, rather than reaching for a specialised vector database. The discipline is the contribution: schema rigour, real-data tests against a real Postgres + pgvector, and a clean SDK-agnostic interface.

## Acknowledgements / inspiration

MemorySQL took inspiration from pre-existing solutions like LangChain, LlamaIndex, Letta, Mem0, and Zep. The goal was to understand the industry standards for agent memory and build a careful, well-tested version of those ideas on plain Postgres.
