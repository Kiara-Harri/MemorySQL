"""Integration tests for the ingest path — `add_message` and `add_memory`.

Requires a real Postgres database (DSN in `MEMORYSQL_TEST_DSN`); skipped
otherwise via the fixtures in `conftest.py`. Uses the `MockEmbedder`
(deterministic, zero-API), so no Mistral key is needed.

Every test verifies database state directly with the raw `db_connection`
cursor rather than relying on `retrieve()` — the goal here is to exercise
ingest in isolation, not the full read/write round-trip.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

import memorysql
from memorysql.exceptions import MemorySQLError
from memorysql.types import MemoryType


# ---------------------------------------------------------------------------
# add_message
# ---------------------------------------------------------------------------


def unit_test_add_message_returns_uuid(
    configured_db: None,
    test_session_id: UUID,
) -> None:
    """Verify add_message returns a valid UUID for a successful insert.

    Tests: memorysql.add_message in api.py
    Covers: happy path — calling add_message returns a UUID instance.
    Why:    The public contract promises a UUID return value; callers
            need this id to reference the message later (audit, replay).
    """
    # Arrange — fixture wires configure() + creates a session.

    # Act
    message_id = memorysql.add_message(test_session_id, "user", "hello")

    # Assert
    assert isinstance(message_id, UUID)


def unit_test_add_message_persists_row(
    configured_db: None,
    test_session_id: UUID,
    db_connection,
) -> None:
    """Verify the inserted message is readable from the messages table.

    Tests: memorysql.add_message in api.py
    Covers: round-trip — the role and content stored in Postgres match
            the values passed into add_message.
    Why:    Confirms the SQL INSERT actually commits and the columns we
            pass in are the columns that land in the row.
    """
    # Arrange
    message_id = memorysql.add_message(test_session_id, "user", "hello world")

    # Act
    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT role, content FROM messages WHERE id = %s",
            (message_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == "user"
    assert row[1] == "hello world"


def unit_test_add_message_unique_ids(
    configured_db: None,
    test_session_id: UUID,
) -> None:
    """Verify two consecutive add_message calls return distinct UUIDs.

    Tests: memorysql.add_message in api.py
    Covers: id uniqueness — every insert produces a fresh UUID.
    Why:    Confirms the database default `gen_random_uuid()` is firing
            per row; a regression that returned the same id would silently
            corrupt audit trails and joins.
    """
    # Arrange + Act
    first_id = memorysql.add_message(test_session_id, "user", "first")
    second_id = memorysql.add_message(test_session_id, "user", "second")

    # Assert
    assert first_id != second_id


def unit_test_add_message_invalid_role_rejected(
    configured_db: None,
    test_session_id: UUID,
) -> None:
    """Verify the messages.role CHECK constraint rejects unknown roles.

    Tests: memorysql.add_message in api.py
    Covers: error path — a role outside ('user','assistant','system','tool')
            triggers the database CHECK constraint and the error surfaces
            (wrapped as MemorySQLError, or raw psycopg error if the wrap
            is bypassed).
    Why:    The role vocabulary is enforced in SQL by design; callers
            must not be able to write garbage roles. This test is the
            tripwire if the CHECK constraint is ever loosened.
    """
    # Arrange
    import psycopg

    # Act / Assert
    with pytest.raises((MemorySQLError, psycopg.Error)):
        memorysql.add_message(test_session_id, "robot", "boop")


# ---------------------------------------------------------------------------
# add_memory
# ---------------------------------------------------------------------------


def unit_test_add_memory_returns_uuid(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify add_memory returns a valid UUID for a successful insert.

    Tests: memorysql.add_memory in api.py
    Covers: happy path — UUID returned for a minimal valid call.
    Why:    Mirrors add_message's contract; callers need the id to
            touch / consolidate / look up the memory later.
    """
    # Act
    memory_id = memorysql.add_memory(
        test_user_id, "the sky is blue", MemoryType.SEMANTIC
    )

    # Assert
    assert isinstance(memory_id, UUID)


def unit_test_add_memory_persists_columns(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify content, memory_type and user_id are stored faithfully.

    Tests: memorysql.add_memory in api.py
    Covers: round-trip — the three identifying columns (content,
            memory_type, user_id) land in the row exactly as supplied.
    Why:    These three columns drive every downstream filter and
            retrieval; a swap or coercion bug here corrupts everything.
    """
    # Arrange
    memory_id = memorysql.add_memory(
        test_user_id, "Paris is the capital of France", MemoryType.SEMANTIC
    )

    # Act
    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT content, memory_type, user_id FROM memories WHERE id = %s",
            (memory_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == "Paris is the capital of France"
    assert row[1] == "semantic"
    assert row[2] == test_user_id


def unit_test_add_memory_stamps_embedder_name(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify embedding_model is stamped from the configured embedder.

    Tests: memorysql.add_memory in api.py + IngestService.insert_memory
    Covers: the iter 2 addition that stamps `Embedder.name` onto every
            memory row at write time. With MockEmbedder configured, the
            value must be 'mock-embedder'.
    Why:    Future re-embed migrations rely on this column to detect
            stale vectors. If the stamp is missing or wrong, that
            migration script can't tell which rows need re-embedding.
    """
    # Arrange
    memory_id = memorysql.add_memory(test_user_id, "test", MemoryType.SEMANTIC)

    # Act
    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT embedding_model FROM memories WHERE id = %s",
            (memory_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == "mock-embedder"


def unit_test_add_memory_default_confidence(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify confidence defaults to 1 when not supplied.

    Tests: memorysql.add_memory in api.py
    Covers: default-argument behaviour — omitting the keyword-only
            `confidence` parameter results in confidence=1 in the row.
    Why:    The CHECK constraint `confidence >= 1` means a default of
            0 (the historical "uninitialised" default) would crash on
            insert. The schema default of 1 must be honoured.
    """
    # Arrange + Act
    memory_id = memorysql.add_memory(test_user_id, "test", MemoryType.SEMANTIC)

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT confidence FROM memories WHERE id = %s", (memory_id,)
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == 1


def unit_test_add_memory_default_access_count(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify access_count defaults to 0 on a new memory.

    Tests: memorysql.add_memory in api.py
    Covers: default-argument behaviour — fresh rows have access_count=0
            (the schema default) until touch() bumps it.
    Why:    access_count drives the eviction filter and retrieval scoring.
            A fresh row must not look "popular" before anyone has used it.
    """
    # Arrange + Act
    memory_id = memorysql.add_memory(test_user_id, "test", MemoryType.SEMANTIC)

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT access_count FROM memories WHERE id = %s", (memory_id,)
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == 0


def unit_test_add_memory_last_accessed_null(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify last_accessed_at is NULL on a freshly-inserted memory.

    Tests: memorysql.add_memory in api.py
    Covers: schema contract — last_accessed_at has no default and stays
            NULL until touch() is called.
    Why:    Per iter 2, the eviction filter is `WHERE last_accessed_at
            IS NULL AND created_at < NOW() - 30 days`. If a fresh row
            had a non-NULL last_accessed_at, it would never be evictable
            even when never touched.
    """
    # Arrange + Act
    memory_id = memorysql.add_memory(test_user_id, "test", MemoryType.SEMANTIC)

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT last_accessed_at FROM memories WHERE id = %s",
            (memory_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] is None


def unit_test_add_memory_explicit_confidence(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify a caller-supplied confidence value is stored verbatim.

    Tests: memorysql.add_memory in api.py
    Covers: confidence=3 passed through to the row.
    Why:    Consolidation writes confidence equal to cluster size to
            indicate evidence strength. The plumbing must not coerce
            or clamp the supplied value.
    """
    # Arrange + Act
    memory_id = memorysql.add_memory(
        test_user_id, "test", MemoryType.SEMANTIC, confidence=3
    )

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT confidence FROM memories WHERE id = %s", (memory_id,)
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == 3


def unit_test_add_memory_consolidated_from_ids(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify consolidated_from_ids array is stored as a UUID[].

    Tests: memorysql.add_memory in api.py
    Covers: array column round-trip — supplying [uuid1, uuid2] writes
            both elements into the consolidated_from_ids array.
    Why:    Consolidation writes this column to record provenance.
            A bug that flattens, drops, or corrupts the array silently
            destroys traceability of consolidated semantics.
    """
    # Arrange
    source_one = uuid4()
    source_two = uuid4()

    # Act
    memory_id = memorysql.add_memory(
        test_user_id,
        "consolidated content",
        MemoryType.SEMANTIC,
        consolidated_from_ids=[source_one, source_two],
    )

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT consolidated_from_ids FROM memories WHERE id = %s",
            (memory_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    stored_ids = row[0]
    assert stored_ids is not None
    assert len(stored_ids) == 2
    assert set(stored_ids) == {source_one, source_two}
