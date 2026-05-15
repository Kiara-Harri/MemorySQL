"""Pytest fixtures for the MemorySQL test suite.

Critical fixture: `cached_embedder`. Per iter 2 resolution, the
production embedder boundary has NO cache (real user inputs do not
repeat — caching there was speculative). Tests, on the other hand,
hit the same fixture strings repeatedly, so the cache lives at the
TEST LAYER ONLY. This file is the canonical home for it.

Production code must NOT import this module. The cache is a
test-fixture concern, not a production concern.
"""

from __future__ import annotations

import functools
import hashlib
import math
import os
import random
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest


# ---------------------------------------------------------------------------
# MockEmbedder — deterministic, zero-dependency embedder for tests that do
# not need a real Mistral round-trip. Same text always yields the same vector
# and vectors are L2-normalised, so cosine similarity behaves correctly.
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
# Mock embedder fixture — for tests that don't need real Mistral embeddings.
# ---------------------------------------------------------------------------

@pytest.fixture()
def mock_embedder() -> MockEmbedder:
    return MockEmbedder()


# ---------------------------------------------------------------------------
# Embedder fixture — Mistral wrapped in lru_cache for repeated test inputs.
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def cached_embedder() -> Any:
    """A `MistralEmbedder` with `embed()` wrapped in `lru_cache`.

    Test-layer cache only — never imported by production code. Repeated
    test inputs (the same fixture strings across tests) hit the cache;
    the real Mistral API is hit at most once per unique string in the
    test session.
    """
    if not os.environ.get("Embedding_Model_API"):
        pytest.skip("Embedding_Model_API not set — embedder-backed tests skipped.")

    from memory.embedding import MistralEmbedder

    embedder = MistralEmbedder()
    embedder.embed = functools.lru_cache(maxsize=512)(embedder.embed)
    return embedder


# ---------------------------------------------------------------------------
# Database fixtures — connection + clean-slate truncation between tests.
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def db_connection() -> Iterator[Any]:
    """A psycopg connection to the test Postgres (DSN from `MEMORYSQL_TEST_DSN`)."""
    dsn = os.environ.get("MEMORYSQL_TEST_DSN")
    if not dsn:
        pytest.skip("MEMORYSQL_TEST_DSN not set — database tests skipped.")

    from memory.db import apply_migrations, get_connection

    conn = get_connection(dsn)
    apply_migrations(conn)
    yield conn
    conn.close()


@pytest.fixture(autouse=False)
def clean_db(db_connection: Any) -> Iterator[None]:
    """TRUNCATE every table between tests so each test sees a clean schema.

    Marked `autouse=False` — opt-in per test. Tests that need persistence
    across a session opt in explicitly; isolation is the default.
    """
    yield
    with db_connection.cursor() as cur:
        cur.execute(
            "TRUNCATE TABLE deleted_memories, memories, messages, sessions, "
            "external_identities, users RESTART IDENTITY CASCADE"
        )
    db_connection.commit()


# ---------------------------------------------------------------------------
# Configured-DB fixture — wires the public API to the test DB + MockEmbedder.
# Most integration tests use this so they can exercise the full surface
# without needing a Mistral API key.
# ---------------------------------------------------------------------------

@pytest.fixture()
def configured_db(db_connection: Any, clean_db: None) -> Iterator[None]:
    """Configure `memory` against the test DB with a `MockEmbedder`."""
    import memory
    from memory import api

    memory.configure(
        dsn=os.environ["MEMORYSQL_TEST_DSN"],
        embedder=MockEmbedder(),
    )

    # Seed the test user so the FK constraints introduced by 0002_auth.sql
    # (sessions.user_id, memories.user_id -> users.id) are satisfied.
    with db_connection.cursor() as cur:
        cur.execute(
            "INSERT INTO users (id) VALUES (%s) ON CONFLICT (id) DO NOTHING",
            (_TEST_USER_ID,),
        )
    db_connection.commit()

    yield
    # Close the connection opened by configure() so any open transaction
    # releases its ACCESS SHARE locks before clean_db's TRUNCATE runs.
    if api._conn is not None:
        api._conn.close()
    api._conn = None
    api._embedder = None


# ---------------------------------------------------------------------------
# Test identity fixtures — stable user UUID and a freshly-created session.
# ---------------------------------------------------------------------------

_TEST_USER_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")


@pytest.fixture()
def test_user_id() -> UUID:
    return _TEST_USER_ID


@pytest.fixture()
def test_session_id(configured_db: None, test_user_id: UUID) -> UUID:
    from memory import api
    from memory.storage import IngestService

    svc = IngestService(api._conn, api._embedder)
    return svc.insert_session(test_user_id)
