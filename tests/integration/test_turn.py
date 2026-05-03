"""Integration tests for the `turn()` context manager.

`turn()` composes `add_message` (user turn on enter), `retrieve` (context
on enter), and `add_message` (assistant turn on exit, conditional on
`record_assistant_response` having been called).

Requires a real Postgres database (DSN in `MEMORYSQL_TEST_DSN`); skipped
otherwise via the fixtures in `conftest.py`.
"""

from __future__ import annotations

from uuid import UUID

import memorysql


# ---------------------------------------------------------------------------
# Context manager behaviour
# ---------------------------------------------------------------------------


def unit_test_turn_enters_without_error(
    configured_db: None,
    test_session_id: UUID,
    test_user_id: UUID,
) -> None:
    """Verify entering the turn context with valid args does not raise.

    Tests: memorysql.turn in api.py
    Covers: happy path — context-manager entry succeeds for an existing
            session and configured library.
    Why:    Every turn-using flow depends on this; the smoke test must
            pass before any sub-behaviour matters.
    """
    # Arrange + Act / Assert — must not raise
    with memorysql.turn(test_session_id, test_user_id, "hello"):
        pass


def unit_test_turn_exposes_context_list(
    configured_db: None,
    test_session_id: UUID,
    test_user_id: UUID,
) -> None:
    """Verify the yielded turn object exposes a list-typed `context` field.

    Tests: memorysql.turn / _Turn in api.py
    Covers: API surface — `t.context` is always a list (possibly empty).
    Why:    Callers iterate `for memory in t.context`; a None or scalar
            would crash that loop. An empty list is the right "no
            memories yet" sentinel.
    """
    # Arrange + Act
    with memorysql.turn(test_session_id, test_user_id, "hello") as active_turn:
        retrieved_context = active_turn.context

    # Assert
    assert isinstance(retrieved_context, list)


def unit_test_turn_writes_user_message(
    configured_db: None,
    test_session_id: UUID,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify that exiting the turn leaves a user message in the DB.

    Tests: memorysql.turn in api.py
    Covers: side effect — entering the context writes the user message
            via add_message under the supplied session.
    Why:    The whole point of `turn()` is to record the conversation;
            if the user message is not persisted, the audit trail is
            incomplete.
    """
    # Arrange + Act
    with memorysql.turn(test_session_id, test_user_id, "hello"):
        pass

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT role, content FROM messages "
            "WHERE session_id = %s AND role = 'user'",
            (test_session_id,),
        )
        rows = cur.fetchall()

    # Assert
    assert len(rows) == 1
    assert rows[0][0] == "user"
    assert rows[0][1] == "hello"


def unit_test_turn_records_assistant_response(
    configured_db: None,
    test_session_id: UUID,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify record_assistant_response writes an assistant message on exit.

    Tests: memorysql.turn / _Turn.record_assistant_response in api.py
    Covers: deferred-write contract — calling record_assistant_response
            inside the block produces an assistant row in the DB after
            the block exits.
    Why:    The lazy assistant-write pattern is the heart of the
            context manager; it lets the user call their LLM SDK
            inside the `with` block without coupling the library to
            any SDK.
    """
    # Arrange + Act
    with memorysql.turn(test_session_id, test_user_id, "hello") as active_turn:
        active_turn.record_assistant_response("hi back")

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT role, content FROM messages "
            "WHERE session_id = %s AND role = 'assistant'",
            (test_session_id,),
        )
        rows = cur.fetchall()

    # Assert
    assert len(rows) == 1
    assert rows[0][0] == "assistant"
    assert rows[0][1] == "hi back"


def unit_test_turn_skips_assistant_when_not_recorded(
    configured_db: None,
    test_session_id: UUID,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify no assistant row is written if record_assistant_response is unused.

    Tests: memorysql.turn in api.py
    Covers: conditional write — the assistant message is only persisted
            when the caller explicitly records a response. A user who
            cancels mid-turn (no LLM response) should leave only the
            user message in the DB.
    Why:    Avoids ghost-write bugs where an empty assistant row would
            poison future retrieval and summary contexts.
    """
    # Arrange + Act
    with memorysql.turn(test_session_id, test_user_id, "hello"):
        pass

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM messages "
            "WHERE session_id = %s AND role = 'assistant'",
            (test_session_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == 0


def unit_test_turn_full_roundtrip_writes_two_messages(
    configured_db: None,
    test_session_id: UUID,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify a complete turn writes exactly one user + one assistant row.

    Tests: memorysql.turn end-to-end
    Covers: combined behaviour — enter + record_assistant_response + exit
            produces exactly 2 messages in the session.
    Why:    Catches double-write or missing-write regressions in either
            half of the context-manager flow.
    """
    # Arrange + Act
    with memorysql.turn(test_session_id, test_user_id, "user msg") as active_turn:
        active_turn.record_assistant_response("assistant msg")

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id = %s",
            (test_session_id,),
        )
        row = cur.fetchone()

    # Assert
    assert row is not None
    assert row[0] == 2
