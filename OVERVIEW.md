# MemorySQL

**Give your AI agent a memory. Powered by Postgres.**

MemorySQL is a Python library that adds persistent, searchable memory to any AI agent or chatbot. Your agent remembers facts about users, learns from past mistakes, and picks up where it left off — across sessions, across restarts, across time.

---

## The problem

AI agents forget. Every new conversation starts blank. You can stuff previous messages into the context window, but that breaks down quickly — it gets expensive, hits token limits, and is the wrong shape. You do not want to replay 200 messages; you want the three facts that actually matter right now.

MemorySQL solves this by storing memories in Postgres and fetching only the ones relevant to the current message.

---

## What you get

- **Persistent memory across sessions** — memories survive restarts and are tied to a user identity, not a conversation
- **Semantic search** — retrieves memories by meaning, not keyword. "Postgres performance issue" finds "we had a slow query last month"
- **Three memory types** — facts about the user, past problem outcomes, and communication preferences (more on this below)
- **Works with any LLM SDK** — OpenAI, Anthropic, Mistral, or anything else. MemorySQL handles the memory; you handle the LLM call
- **Plain Postgres** — inspect memories with `psql`, back them up like any other table, no proprietary format

---

## Quickstart

**Prerequisites:** Postgres 15+ with the [pgvector](https://github.com/pgvector/pgvector) extension, and a [Mistral](https://mistral.ai) API key for embeddings.

```bash
pip install memorysql
```

Run the migration once to create the schema:

```bash
psql "$DATABASE_URL" -f migrations/0001_initial.sql
```

Configure once at startup:

```python
import memorysql
from memorysql.embedder import MistralEmbedder

memorysql.configure(
    dsn="postgresql://user:password@localhost/mydb",
    embedder=MistralEmbedder(api_key="your-mistral-key"),
)
```

Store a memory and retrieve it:

```python
from uuid import uuid4
from memorysql.types import MemoryType

user_id = uuid4()

memorysql.add_memory(user_id, "User prefers concise answers.", MemoryType.PROCEDURAL)

results = memorysql.retrieve("how should I respond?", user_id, top_k=3)
print(results[0].content)  # "User prefers concise answers."
```

---

## Wiring it into your agent

MemorySQL works around your existing LLM call — it does not replace it or wrap it.

### With OpenAI

```python
from openai import OpenAI
import memorysql
from uuid import uuid4

client = OpenAI()
user_id = uuid4()

with memorysql.turn(session_id, user_id, user_message) as turn:
    context = "\n".join(m.content for m in turn.context)
    response = client.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": f"Relevant memories:\n{context}"},
            {"role": "user",   "content": user_message},
        ],
    )
    turn.record_assistant_response(response.choices[0].message.content)
```

### With Anthropic

```python
import anthropic
import memorysql
from uuid import uuid4

client = anthropic.Anthropic()
user_id = uuid4()

with memorysql.turn(session_id, user_id, user_message) as turn:
    context = "\n".join(m.content for m in turn.context)
    response = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=1024,
        system=f"Relevant memories:\n{context}",
        messages=[{"role": "user", "content": user_message}],
    )
    turn.record_assistant_response(response.content[0].text)
```

If you prefer explicit control over when memory is read and written:

```python
memories = memorysql.retrieve(user_message, user_id, top_k=5)
context  = "\n".join(m.content for m in memories)

# ... your LLM call here ...

memorysql.add_message(session_id, "user",      user_message)
memorysql.add_message(session_id, "assistant", assistant_response)
```

---

## Three memory types

Not all memories are the same. MemorySQL tags each memory with one of three types so retrieval stays precise and the right facts surface at the right time.

### SEMANTIC — who the user is

Stable personal facts that do not change between conversations.

> "Tom is a senior backend engineer at a payments company in London. Uses Python, Go, and Postgres."

Used to personalise responses without asking the same questions every session.

### EPISODIC — what worked and what did not

Past problem/outcome pairs that help future problem-solving skip known dead ends.

> "For Postgres query slowness: adding a composite index had no effect due to stale planner stats. Running ANALYZE fixed it immediately. Prefer checking stats before touching indexes."

This is what lets an agent route past a failed approach it has already tried — a signal for future decisions, not a diary.

### PROCEDURAL — how the user wants to be spoken to

Communication style corrections the user has made explicitly.

> "User prefers concise responses."
> "User prefers UK English spellings."
> "User asked not to use hyphens to join sentences."

Only stored when the user actually corrects the agent's style — never inferred from what the agent chose to do on its own.

---

## Retrieval modes

```python
from memorysql.types import RetrievalMode

# Most relevant by meaning — good for system prompt injection
memorysql.retrieve(query, user_id, mode=RetrievalMode.SEMANTIC, top_k=5)

# Most recent — good for session recap
memorysql.retrieve(query, user_id, mode=RetrievalMode.RECENCY,  top_k=10)

# Semantic + recency combined — recommended default
memorysql.retrieve(query, user_id, mode=RetrievalMode.HYBRID,   top_k=5)

# Filter to one memory type
from memorysql.types import MemoryType
memorysql.retrieve(query, user_id, mode=RetrievalMode.SEMANTIC,
                   memory_type=MemoryType.EPISODIC)
```

---

## Memory lifecycle

Beyond storage and retrieval, MemorySQL ships five workers you can call at any point in your pipeline:

| Worker | What it does |
|---|---|
| `workers.consolidate(user_id)` | Clusters near-duplicate episodic memories into a single high-confidence semantic memory |
| `workers.evict()` | Moves old, never-accessed memories to an audit table rather than hard-deleting them |
| `workers.dedupe_check(content, user_id)` | Returns `True` if a near-identical memory already exists — call before `add_memory` to skip duplicates |
| `workers.summarise(session_id)` | Rolls a long session into a summary field |
| `workers.promote(session_id)` | Extracts memorable facts from a closed session and stores them as long-term memories |

Workers are plain functions — call them from a cron job, a post-session hook, or wherever fits your deployment.

---

## Bring your own embedder

MemorySQL ships with Mistral embeddings by default but is not tied to any provider. Implement two things and it works:

```python
class MyEmbedder:
    dim: int = 1536  # your model's output dimension

    def embed(self, text: str) -> list[float]:
        # call your embedding API here
        ...

memorysql.configure(dsn=..., embedder=MyEmbedder())
```

OpenAI, Cohere, sentence-transformers, and on-prem Ollama all work this way. One thing to know: a database is built around one embedder. Switching providers on an existing database requires re-embedding existing memories, as vectors live in that model's vector space.

---

## What MemorySQL is not

- Not an LLM SDK wrapper — it has no opinion about which model you call
- Not a hosted service — you run it against your own Postgres
- Not a replacement for a dedicated vector database at very large scale — it is designed for per-user memory at product scale, not billion-vector retrieval
- Not opinionated about scheduling — when workers run is your deployment concern

---

## Status

v1 and v1.5 are complete and fully tested against a real Postgres + pgvector instance with real embeddings. All six public operations and five lifecycle workers are shipped.
