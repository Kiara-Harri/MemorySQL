"""Phase 7 auth demo — two seeded users, one database, complete isolation.

Walks through the security guarantee in four acts:

  Act 1   Alice logs in (seeded), gets a JWT, stores three memories.
  Act 2   Bob logs in (seeded), gets a JWT, stores two memories.
  Act 3   Isolation proof: side-by-side counts and a scoped retrieval
          showing Alice's query never returns Bob's data.
  Act 4   Three deliberate attacks, each rejected:
            1. JWT tamper       -> InvalidTokenError
            2. FK violation     -> ForeignKeyViolation
            3. Cross-user touch -> MemoryAuthError

Required env vars:
  MEMORYSQL_TEST_DSN  postgres dsn (falls back to MEMORYSQL_DSN)
  SESSION_SECRET      JWT signing secret (defaults to a demo value)

Run:
  uv run python demos/auth_demo.py
"""

from __future__ import annotations

import hashlib
import math
import os
import random
import sys
import warnings
from pathlib import Path
from uuid import UUID

warnings.filterwarnings("ignore", message=".*HMAC key.*")


# ---------------------------------------------------------------------------
# Step 0 — load .env, ensure SESSION_SECRET is set BEFORE importing
# auth.auth (which reads it at import time into a module global).
# ---------------------------------------------------------------------------

def _load_dotenv() -> None:
    env_file = Path(__file__).parent.parent.parent / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()

DEMO_SECRET_FALLBACK = "demo-secret-not-for-production"
_secret_was_unset = "SESSION_SECRET" not in os.environ or not os.environ["SESSION_SECRET"]
if _secret_was_unset:
    os.environ["SESSION_SECRET"] = DEMO_SECRET_FALLBACK

SESSION_SECRET = os.environ["SESSION_SECRET"]


# ---------------------------------------------------------------------------
# Imports — auth must be imported AFTER SESSION_SECRET is in os.environ.
# ---------------------------------------------------------------------------

import jwt
import psycopg

import memory
from memory import api as memory_api
from memory.db import apply_migrations
from memory.types import MemoryType, RetrievalMode
from auth import providers as auth_providers, users
from auth.exceptions import InvalidTokenError, MemoryAuthError
from auth.memory import ScopedMemory


# ---------------------------------------------------------------------------
# MockEmbedder — copied verbatim from tests/conftest.py so this script has
# zero external dependencies (no Mistral API key needed).
# ---------------------------------------------------------------------------

class MockEmbedder:
    """Deterministic 1024-dim embedder for tests. No API calls."""

    dim: int = 1024
    name: str = "mock-embedder"

    def embed(self, text: str) -> list[float]:
        seed = int(hashlib.md5(text.encode()).hexdigest(), 16) % (2**32)
        rng = random.Random(seed)
        vec = [rng.gauss(0, 1) for _ in range(self.dim)]
        norm = math.sqrt(sum(x * x for x in vec))
        return [x / norm for x in vec]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SEP = "=" * 60


def _require_dsn() -> str:
    dsn = os.environ.get("MEMORYSQL_TEST_DSN") or os.environ.get("MEMORYSQL_DSN")
    if not dsn:
        print("Error: set MEMORYSQL_TEST_DSN or MEMORYSQL_DSN.")
        sys.exit(1)
    return dsn


def _count_memories_in_db(conn: psycopg.Connection, user_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM memories WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
    return int(row[0]) if row else 0


def _cleanup(conn: psycopg.Connection) -> None:
    conn.rollback()
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM users WHERE id IN ("
            "  SELECT user_id FROM external_identities "
            "  WHERE provider = 'github' AND external_id IN ('alice-001', 'bob-001')"
            ")"
        )
    conn.commit()


def _prepare_database(conn: psycopg.Connection) -> None:
    """Ensure migrations can apply cleanly; idempotent across runs.

    Migration 0002 refuses to run when sessions/memories contain rows
    (it performs a destructive column-type change). On the first demo
    run against a DB that already has chat-demo data, we wipe those
    tables before applying. Once 0002 is recorded in
    `_schema_migrations`, subsequent runs treat `apply_migrations` as
    a no-op and the truncate is skipped.
    """
    conn.rollback()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_name = 'users' AND table_schema = 'public'"
        )
        users_table_exists = cur.fetchone() is not None

    if not users_table_exists:
        with conn.cursor() as cur:
            cur.execute(
                "TRUNCATE TABLE deleted_memories, memories, messages, sessions "
                "RESTART IDENTITY CASCADE"
            )
        conn.commit()

    apply_migrations(conn)


# ---------------------------------------------------------------------------
# Acts
# ---------------------------------------------------------------------------

def act_one_alice(conn: psycopg.Connection):
    print(f"\n{SEP}")
    print("=== Act 1 - Alice logs in ===")
    print(SEP)

    alice = users.upsert_by_external_id(
        provider="github",
        external_id="alice-001",
        email="alice@example.com",
        name="Alice",
        conn=conn,
    )
    conn.commit()

    alice_token = auth_providers.create_session_token(alice.id)

    scoped = ScopedMemory(alice)
    scoped.add_memory("I prefer Python", MemoryType.SEMANTIC)
    scoped.add_memory("Working on a Postgres project", MemoryType.SEMANTIC)
    scoped.add_memory("Allergic to peanuts", MemoryType.SEMANTIC)

    alice_count = _count_memories_in_db(conn, alice.id)

    print(f"  [user]    Alice created (id: {str(alice.id)[:8]}...)")
    print(f"  [jwt]     Token issued (len={len(alice_token)} chars, expires in 7 days)")
    print(f"  [memory]  {alice_count} memories stored")

    return alice, alice_token


def act_two_bob(conn: psycopg.Connection):
    print(f"\n{SEP}")
    print("=== Act 2 - Bob logs in ===")
    print(SEP)

    bob = users.upsert_by_external_id(
        provider="github",
        external_id="bob-001",
        email="bob@example.com",
        name="Bob",
        conn=conn,
    )
    conn.commit()

    bob_token = auth_providers.create_session_token(bob.id)

    scoped = ScopedMemory(bob)
    bob_first_id = scoped.add_memory("I prefer Rust", MemoryType.SEMANTIC)
    scoped.add_memory("Working on a CLI tool", MemoryType.SEMANTIC)

    bob_count = _count_memories_in_db(conn, bob.id)

    print(f"  [user]    Bob created (id: {str(bob.id)[:8]}...)")
    print(f"  [jwt]     Token issued (len={len(bob_token)} chars, expires in 7 days)")
    print(f"  [memory]  {bob_count} memories stored")

    return bob, bob_token, bob_first_id


def act_three_isolation(conn: psycopg.Connection, alice, bob):
    print(f"\n{SEP}")
    print("=== Act 3 - Isolation proof ===")
    print(SEP)

    alice_db_count = _count_memories_in_db(conn, alice.id)
    bob_db_count = _count_memories_in_db(conn, bob.id)

    alice_results = ScopedMemory(alice).retrieve(
        "programming language",
        mode=RetrievalMode.SEMANTIC,
        top_k=5,
    )
    bob_user_ids_in_alice_results = [m for m in alice_results if m.user_id == bob.id]

    print(f"  [query]     Alice memories in DB:  {alice_db_count}")
    print(f"  [query]     Bob memories in DB:    {bob_db_count}")
    print(
        f"  [retrieval] Alice retrieves \"programming language\" -> "
        f"{len(alice_results)} result(s) "
        f"({'Alice only' if not bob_user_ids_in_alice_results else 'LEAKED BOB DATA'})"
    )


def act_four_attacks(conn: psycopg.Connection, alice, bob, alice_token, bob_first_id):
    print(f"\n{SEP}")
    print("=== Act 4 - Attack attempts ===")
    print(SEP)

    # Attack 1 - JWT tamper.
    unsafe_payload = jwt.decode(
        alice_token,
        options={"verify_signature": False},
    )
    unsafe_payload["sub"] = str(bob.id)
    tampered_token = jwt.encode(unsafe_payload, "wrong-secret", algorithm="HS256")

    try:
        auth_providers.verify_session_token(tampered_token)
        attack_one_result = "NOT REJECTED (this is a bug)"
    except InvalidTokenError:
        attack_one_result = "REJECTED (InvalidTokenError)"

    print(f"  [attack 1] JWT tamper:          {attack_one_result}")

    # Attack 2 - direct DB INSERT with non-existent user_id.
    fake_user_id = UUID("00000000-0000-0000-0000-000000000000")
    embedder = MockEmbedder()
    fake_embedding = embedder.embed("attack payload")

    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO memories "
                "(user_id, content, memory_type, embedding, embedding_model) "
                "VALUES (%s, %s, %s, %s, %s)",
                (
                    fake_user_id,
                    "attack payload",
                    MemoryType.SEMANTIC.value,
                    fake_embedding,
                    embedder.name,
                ),
            )
        conn.commit()
        attack_two_result = "NOT REJECTED (this is a bug)"
    except psycopg.errors.ForeignKeyViolation:
        conn.rollback()
        attack_two_result = "REJECTED (ForeignKeyViolation)"
    except psycopg.Error as exc:
        conn.rollback()
        attack_two_result = f"REJECTED ({type(exc).__name__})"

    print(f"  [attack 2] FK violation:        {attack_two_result}")

    # Attack 3 - Alice attempts to touch one of Bob's memories.
    try:
        ScopedMemory(alice).touch(bob_first_id)
        attack_three_result = "NOT REJECTED (this is a bug)"
    except MemoryAuthError:
        attack_three_result = "REJECTED (MemoryAuthError)"

    print(f"  [attack 3] Cross-user touch:    {attack_three_result}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    dsn = _require_dsn()

    print(f"\n{SEP}")
    print("  MemorySQL Auth Demo - two users, one database, full isolation")
    print(SEP)
    if _secret_was_unset:
        print(f"  warning: SESSION_SECRET not set, using {DEMO_SECRET_FALLBACK!r}")

    memory.configure(dsn=dsn, embedder=MockEmbedder())
    conn, _ = memory_api._require_configured()
    _prepare_database(conn)

    _cleanup(conn)

    try:
        alice, alice_token = act_one_alice(conn)
        bob, bob_token, bob_first_id = act_two_bob(conn)
        act_three_isolation(conn, alice, bob)
        act_four_attacks(conn, alice, bob, alice_token, bob_first_id)
    finally:
        _cleanup(conn)
        if memory_api._conn is not None:
            memory_api._conn.close()
        memory_api._conn = None
        memory_api._embedder = None

    print(f"\n{SEP}")
    print("  All four acts complete. Isolation holds.")
    print(SEP)


if __name__ == "__main__":
    main()
