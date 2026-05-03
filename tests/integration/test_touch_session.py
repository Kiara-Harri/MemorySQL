"""Integration tests for `touch(memory_id)` and `end_session(session_id)`.

Both operations are simple UPDATE statements on the public API. The tests
verify state in the database directly via `db_connection`, since both
functions return None.

Requires a real Postgres database (DSN in `MEMORYSQL_TEST_DSN`); skipped
otherwise via the fixtures in `conftest.py`.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import memorysql
from memorysql.types import MemoryType


# ---------------------------------------------------------------------------
# touch(memory_id)
# ---------------------------------------------------------------------------


def unit_test_touch_sets_last_accessed_at(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify touch() sets last_accessed_at from NULL to a timestamp.

    Tests: memorysql.touch in api.py
    Covers: state transition — last_accessed_at moves from NULL (insert
            default) to a non-NULL timestamp after touch().
    Why:    Per iter 2, last_accessed_at IS NULL is the eviction-filter
            sentinel. touch() must clear that sentinel — otherwise a
            touched memory still looks evictable.
    """
    # Arrange
    memory_id = memorysql.add_memory(test_user_id, "fact", MemoryType.SEMANTIC)

    # Act
    memorysql.touch(memory_id)

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT last_accessed_at FROM memories WHERE id = %s",
            (memory_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] is not None


def unit_test_touch_increments_access_count(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify a single touch() raises access_count from 0 to 1.

    Tests: memorysql.touch in api.py
    Covers: counter increment — access_count = access_count + 1.
    Why:    Future retrieval-scoring extensions may weigh access_count;
            even today, debugging benefits from a faithful usage counter.
    """
    # Arrange
    memory_id = memorysql.add_memory(test_user_id, "fact", MemoryType.SEMANTIC)

    # Act
    memorysql.touch(memory_id)

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT access_count FROM memories WHERE id = %s",
            (memory_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == 1


def unit_test_touch_twice_increments_to_two(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify two touch() calls leave access_count at 2.

    Tests: memorysql.touch in api.py
    Covers: idempotent counter behaviour across calls — each touch is a
            fresh +1, not a "set to 1" operation.
    Why:    Catches a regression where the UPDATE sets access_count=1
            instead of incrementing — would silently cap usage signal
            at 1 forever.
    """
    # Arrange
    memory_id = memorysql.add_memory(test_user_id, "fact", MemoryType.SEMANTIC)

    # Act
    memorysql.touch(memory_id)
    memorysql.touch(memory_id)

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT access_count FROM memories WHERE id = %s",
            (memory_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == 2


def unit_test_touch_unknown_id_does_not_raise(
    configured_db: None,
) -> None:
    """Verify touch() on a non-existent memory id is a no-op, not a crash.

    Tests: memorysql.touch in api.py
    Covers: edge case — UPDATE WHERE id=<unknown> matches zero rows. The
            implementation does not raise on zero rows affected; that is
            the deliberate contract for this function.
    Why:    Concurrent flows may touch a memory just after eviction
            removed it; raising would force every caller to wrap with
            try/except. A silent no-op is the documented behaviour.
    """
    # Arrange
    unknown_id = uuid4()

    # Act / Assert — must not raise
    memorysql.touch(unknown_id)


# ---------------------------------------------------------------------------
# end_session(session_id)
# ---------------------------------------------------------------------------


def unit_test_end_session_sets_ended_at(
    configured_db: None,
    test_session_id: UUID,
    db_connection,
) -> None:
    """Verify end_session() sets sessions.ended_at from NULL to a timestamp.

    Tests: memorysql.end_session in api.py
    Covers: state transition — ended_at moves from NULL to non-NULL.
    Why:    Per the schema, ended_at is the sentinel that allows
            summarise() and promote() to fire on a closed session;
            without this update, those workers would never run.
    """
    # Act
    memorysql.end_session(test_session_id)

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT ended_at FROM sessions WHERE id = %s",
            (test_session_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] is not None


def unit_test_end_session_idempotent(
    configured_db: None,
    test_session_id: UUID,
) -> None:
    """Verify calling end_session() twice does not raise.

    Tests: memorysql.end_session in api.py
    Covers: idempotency — UPDATE re-applied on an already-ended session.
    Why:    Closing a session is often called from a finally / context
            manager exit; double-calls happen in practice (retry loops,
            redundant cleanup). The function must tolerate that.
    """
    # Act / Assert — must not raise on either call
    memorysql.end_session(test_session_id)
    memorysql.end_session(test_session_id)
