"""Unit tests for the `configure()` guard in `memorysql.api`.

Every public operation must refuse to run before `configure(...)` has
bound a connection and an embedder. These tests reset the module-level
state to None at the start of each test, then assert that each
operation raises `MemorySQLError`.

No DB is involved — the guard fires before any SQL is issued.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import pytest

import memorysql
from memorysql.exceptions import MemorySQLError
from memorysql.types import MemoryType


# ---------------------------------------------------------------------------
# State reset — autouse within this file only.
# ---------------------------------------------------------------------------
# Saves the existing module-level state, blanks it for the test, and
# restores it afterwards so tests in other files (which may rely on a
# configured api) are not disturbed.


@pytest.fixture(autouse=True)
def reset_api_state() -> Iterator[None]:
    """Reset memorysql.api._conn / _embedder to None for the duration of the test."""
    import memorysql.api as api_mod

    saved_conn = api_mod._conn
    saved_embedder = api_mod._embedder

    api_mod._conn = None
    api_mod._embedder = None

    yield

    api_mod._conn = saved_conn
    api_mod._embedder = saved_embedder


# ---------------------------------------------------------------------------
# Guard assertions — one per public operation.
# ---------------------------------------------------------------------------


def test_add_message_requires_configure() -> None:
    """add_message() raises MemorySQLError before configure() is called.

    Tests:  calling add_message with arbitrary uuids/strings raises
            `MemorySQLError`.
    Covers: the first line of `add_message` — `_require_configured()`
            — must fire before any IngestService work.
    Edge cases: the role/content args are well-formed; the error must
            come from the guard, not from arg validation.
    Why:    silently accepting writes against a None connection would
            corrupt later state; failing fast is the contract.
    """
    with pytest.raises(MemorySQLError):
        memorysql.add_message(uuid4(), "user", "hi")


def test_add_memory_requires_configure() -> None:
    """add_memory() raises MemorySQLError before configure() is called.

    Tests:  calling add_memory with a uuid, content, and MemoryType
            raises `MemorySQLError`.
    Covers: same guard as add_message, exercised on the long-term
            memory write path.
    Edge cases: MemoryType.SEMANTIC is a valid enum, so the failure
            cannot be attributed to enum coercion.
    Why:    the guard is shared infrastructure; if it ever stops
            covering one operation, that operation becomes a silent
            bug that only manifests on the first DB call.
    """
    with pytest.raises(MemorySQLError):
        memorysql.add_memory(uuid4(), "content", MemoryType.SEMANTIC)


def test_retrieve_requires_configure() -> None:
    """retrieve() raises MemorySQLError before configure() is called.

    Tests:  calling retrieve with a query string and user uuid raises
            `MemorySQLError`.
    Covers: the read path of the public API — guards must apply
            symmetrically to reads and writes.
    Edge cases: default top_k and mode are used; the failure comes
            from the guard, not from invalid retrieval parameters.
    Why:    a None connection on a read path would surface as an
            AttributeError; the typed MemorySQLError is the documented
            contract.
    """
    with pytest.raises(MemorySQLError):
        memorysql.retrieve("query", uuid4())


def test_touch_requires_configure() -> None:
    """touch() raises MemorySQLError before configure() is called.

    Tests:  calling touch with a uuid raises `MemorySQLError`.
    Covers: the access-tracking write path — without a connection,
            the UPDATE cannot run; the guard must catch this first.
    Edge cases: none.
    Why:    consistency — every public operation goes through the
            same configure guard.
    """
    with pytest.raises(MemorySQLError):
        memorysql.touch(uuid4())


def test_end_session_requires_configure() -> None:
    """end_session() raises MemorySQLError before configure() is called.

    Tests:  calling end_session with a uuid raises `MemorySQLError`.
    Covers: the session-close write path — without a connection, the
            UPDATE cannot run; the guard must catch this first.
    Edge cases: none.
    Why:    consistency — every public operation goes through the
            same configure guard.
    """
    with pytest.raises(MemorySQLError):
        memorysql.end_session(uuid4())
