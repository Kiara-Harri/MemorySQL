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

import os
from collections.abc import Iterator
from typing import Any

import pytest

# Phase 4 will use `functools.lru_cache` here to wrap the embedder's
# `embed()` method. The import is deliberately omitted from Phase 2 so
# `ruff --select F401` stays clean against unused imports in stubs.


# ---------------------------------------------------------------------------
# Embedder fixture — Mistral wrapped in lru_cache for repeated test inputs.
# ---------------------------------------------------------------------------
# Phase 4 fills in the body. Skips cleanly if MISTRAL_API_KEY is unset, per
# plan §4.

@pytest.fixture(scope="session")
def cached_embedder() -> Any:
    """A `MistralEmbedder` with `embed()` wrapped in `lru_cache`.

    Test-layer cache only — never imported by production code. Repeated
    test inputs (the same fixture strings across tests) hit the cache;
    the real Mistral API is hit at most once per unique string in the
    test session.
    """
    if not os.environ.get("MISTRAL_API_KEY"):
        pytest.skip("MISTRAL_API_KEY not set — embedder-backed tests skipped.")

    # Phase 4 implementation:
    #   import functools
    #   from memorysql.embedder import MistralEmbedder
    #   embedder = MistralEmbedder()
    #   embedder.embed = functools.lru_cache(maxsize=512)(embedder.embed)
    #   return embedder
    raise NotImplementedError("Phase 4 build — `MistralEmbedder.embed()` not yet implemented.")


# ---------------------------------------------------------------------------
# Database fixtures — connection + clean-slate truncation between tests.
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def db_connection() -> Iterator[Any]:
    """A psycopg connection to the test Postgres (DSN from `MEMORYSQL_TEST_DSN`)."""
    pytest.skip("Phase 4 build — `db_connection` fixture not yet implemented.")
    yield None  # pragma: no cover  -- structural placeholder; never reached


@pytest.fixture(autouse=False)
def clean_db(db_connection: Any) -> Iterator[None]:
    """TRUNCATE every table between tests so each test sees a clean schema.

    Marked `autouse=False` — opt-in per test. Tests that need persistence
    across a session opt in explicitly; isolation is the default.
    """
    pytest.skip("Phase 4 build — `clean_db` fixture not yet implemented.")
    yield None  # pragma: no cover
