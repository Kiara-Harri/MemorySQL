"""Phase 5 security tests for the auth layer.

Nine tests covering constraints C1-C5 plus the JWT-replay attack surface
identified in the Phase 2.5 security review. See
`docs/architecture/memoryauth_signatures.md` for the full constraint list.

DB-backed tests (C2, C3, attack surface) reuse fixtures from `tests/conftest.py`
(`db_connection`, `configured_db`); they skip when `MEMORYSQL_TEST_DSN` is
unset. Pure auth tests (C1, C4, C5) use `monkeypatch` only.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from auth import providers, users
from auth.exceptions import CSRFStateError, MemoryAuthError
from auth.memory import ScopedMemory
from auth.providers import github as _github  # for monkeypatching module-level vars
from auth.types import User

# ---------------------------------------------------------------------------
# Helpers — raw-SQL user / session / memory creation for ownership tests.
# ---------------------------------------------------------------------------


def _insert_user(db_connection: Any) -> UUID:
    """Insert a fresh user row and return its id."""
    with db_connection.cursor() as cur:
        cur.execute(
            "INSERT INTO users (email, name, last_login_at) "
            "VALUES (NULL, NULL, NOW()) RETURNING id"
        )
        row = cur.fetchone()
    db_connection.commit()
    assert row is not None
    return row[0]


def _insert_session(db_connection: Any, user_id: UUID) -> UUID:
    """Insert a fresh session row owned by `user_id`; return the session id."""
    with db_connection.cursor() as cur:
        cur.execute(
            "INSERT INTO sessions (user_id) VALUES (%s) RETURNING id",
            (user_id,),
        )
        row = cur.fetchone()
    db_connection.commit()
    assert row is not None
    return row[0]


def _insert_memory(db_connection: Any, user_id: UUID) -> UUID:
    """Insert a fresh memory row owned by `user_id`; return the memory id."""
    zero_vec = "[" + ",".join(["0"] * 1024) + "]"
    with db_connection.cursor() as cur:
        cur.execute(
            "INSERT INTO memories "
            "(user_id, content, memory_type, embedding, embedding_model) "
            "VALUES (%s, 'fact', 'semantic', %s::vector, 'mock-embedder') "
            "RETURNING id",
            (user_id, zero_vec),
        )
        row = cur.fetchone()
    db_connection.commit()
    assert row is not None
    return row[0]


@pytest.fixture()
def two_users(configured_db: None, db_connection: Any) -> Iterator[tuple[User, User]]:
    """Two persisted users wrapped as `User` dataclasses for ScopedMemory."""
    alice_id = _insert_user(db_connection)
    bob_id = _insert_user(db_connection)
    placeholder_created = datetime.now(UTC)
    alice = User(
        id=alice_id,
        email=None,
        name=None,
        created_at=placeholder_created,
        last_login_at=None,
    )
    bob = User(
        id=bob_id,
        email=None,
        name=None,
        created_at=placeholder_created,
        last_login_at=None,
    )
    yield alice, bob


# ---------------------------------------------------------------------------
# C1 — SESSION_SECRET must be checked before any JWT call.
# ---------------------------------------------------------------------------


def test_create_token_no_secret_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """create_session_token raises RuntimeError when SESSION_SECRET is None.

    Tests:  auth.providers.create_session_token (constraint C1).
    Covers: pre-jwt guard — when SESSION_SECRET is None, the function must
            raise RuntimeError("SESSION_SECRET not set") before any
            jwt.encode call. pyjwt accepts an empty key for HS256 and would
            otherwise mint an effectively-unsigned token.
    Why:    R11 from Phase 2.5 review — unsigned tokens would be forgeable
            by anyone who can hit the /login endpoint of a misconfigured
            deployment.
    """
    monkeypatch.setattr(_github, "SESSION_SECRET", None)

    with pytest.raises(RuntimeError, match="SESSION_SECRET not set"):
        providers.create_session_token(uuid4())


def test_verify_token_no_secret_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """verify_session_token raises RuntimeError when SESSION_SECRET is None.

    Tests:  auth.providers.verify_session_token (constraint C1).
    Covers: symmetric pre-jwt guard on the verify path — the function must
            raise RuntimeError("SESSION_SECRET not set") before any
            jwt.decode call when SESSION_SECRET is None.
    Why:    R11 from Phase 2.5 review — verify must reject the
            no-secret case symmetrically with create, otherwise a
            misconfigured deployment would silently accept any token.
    """
    monkeypatch.setattr(_github, "SESSION_SECRET", None)

    with pytest.raises(RuntimeError, match="SESSION_SECRET not set"):
        providers.verify_session_token("any.jwt.string")


def test_jwt_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    """Encoding then decoding a JWT round-trips the sub claim under a real secret.

    Tests:  auth.providers.create_session_token + verify_session_token.
    Covers: happy path — given a non-empty SESSION_SECRET, the encode-then-
            decode round-trip yields a claims dict whose `sub` is the
            stringified user UUID passed to create_session_token.
    Why:    Smokes the C1 guard in its successful state (secret IS set)
            and confirms the token format (sub claim, HS256) the rest of
            the auth layer relies on.
    """
    monkeypatch.setattr(_github, "SESSION_SECRET", "test-secret-not-real-padded-to-32b")
    user_id = uuid4()

    issued_token = providers.create_session_token(user_id)
    decoded_claims = providers.verify_session_token(issued_token)

    assert decoded_claims["sub"] == str(user_id)


# ---------------------------------------------------------------------------
# C2 — ScopedMemory.add_message must verify session ownership.
# ---------------------------------------------------------------------------


def test_add_message_foreign_session_raises(
    two_users: tuple[User, User],
    db_connection: Any,
) -> None:
    """add_message on a session owned by another user raises MemoryAuthError.

    Tests:  auth.memory.ScopedMemory.add_message (constraint C2).
    Covers: cross-user write — Alice's ScopedMemory must reject a session
            id whose `sessions.user_id` is Bob's.
    Why:    R19 from Phase 2.5 review — without this check, a verified
            user could append messages to any session by guessing or
            leaking the UUID.
    """
    alice, bob = two_users
    bobs_session = _insert_session(db_connection, bob.id)

    alices_memory = ScopedMemory(alice)

    with pytest.raises(MemoryAuthError):
        alices_memory.add_message(bobs_session, "user", "I should not be here")


# ---------------------------------------------------------------------------
# C3 — touch and end_session must verify target ownership.
# ---------------------------------------------------------------------------


def test_touch_foreign_memory_raises(
    two_users: tuple[User, User],
    db_connection: Any,
) -> None:
    """touch on a memory owned by another user raises MemoryAuthError.

    Tests:  auth.memory.ScopedMemory.touch (constraint C3).
    Covers: cross-user state mutation — Alice cannot bump
            last_accessed_at / access_count on a memory whose
            memories.user_id is Bob's.
    Why:    R20 from Phase 2.5 review — touch is a write that influences
            future eviction decisions.
    """
    alice, bob = two_users
    bobs_memory = _insert_memory(db_connection, bob.id)

    alices_memory = ScopedMemory(alice)

    with pytest.raises(MemoryAuthError):
        alices_memory.touch(bobs_memory)


def test_end_session_foreign_session_raises(
    two_users: tuple[User, User],
    db_connection: Any,
) -> None:
    """end_session on a session owned by another user raises MemoryAuthError.

    Tests:  auth.memory.ScopedMemory.end_session (constraint C3).
    Covers: cross-user state mutation on the session-close path — Alice
            cannot set Bob's session.ended_at.
    Why:    R20 from Phase 2.5 review — closing another user's session
            would cause downstream workers to fire against a session the
            closing user does not own.
    """
    alice, bob = two_users
    bobs_session = _insert_session(db_connection, bob.id)

    alices_memory = ScopedMemory(alice)

    with pytest.raises(MemoryAuthError):
        alices_memory.end_session(bobs_session)


# ---------------------------------------------------------------------------
# C4 — handle_callback must reject mismatched OAuth state.
# ---------------------------------------------------------------------------


def test_handle_callback_state_mismatch_raises() -> None:
    """handle_callback with state != expected_state raises CSRFStateError.

    Tests:  auth.providers.handle_callback (constraint C4).
    Covers: CSRF guard — the very first statement compares state to
            expected_state and raises CSRFStateError on mismatch, before
            any HTTP call to GitHub.
    Why:    Without this guard, an attacker could forge an OAuth callback
            with their own code and a stolen session's state cookie.
    """
    with pytest.raises(CSRFStateError):
        providers.handle_callback(
            code="any-code",
            state="from-attacker",
            expected_state="real-server-state",
            conn=None,  # type: ignore[arg-type]  # never reached — state check fires first
        )


# ---------------------------------------------------------------------------
# C5 — User dataclass is frozen; no field may be reassigned.
# ---------------------------------------------------------------------------


def test_user_is_frozen() -> None:
    """Mutating any field on a User instance raises FrozenInstanceError.

    Tests:  auth.types.User (constraint C5).
    Covers: dataclass immutability — User is `@dataclass(frozen=True)`,
            so any attribute reassignment after construction must raise
            dataclasses.FrozenInstanceError.
    Why:    Once handle_callback returns the User to the caller, no
            downstream code may swap the bound identity.
    """
    bound_user = User(
        id=uuid4(),
        email="alice@example.com",
        name="Alice",
        created_at=datetime.now(UTC),
        last_login_at=None,
    )

    with pytest.raises(dataclasses.FrozenInstanceError):
        bound_user.id = uuid4()  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Attack surface — a JWT for a deleted user must fail at the application layer.
# ---------------------------------------------------------------------------


def test_jwt_replay_deleted_user(
    configured_db: None,
    db_connection: Any,
) -> None:
    """A valid JWT for a deleted user resolves to None at users.get_by_id.

    Tests:  auth.users.get_by_id behaviour after CASCADE delete.
    Covers: replay attack — a token issued before a user is deleted
            remains cryptographically valid until expiry. The library's
            defence is that get_by_id returns None for the missing user
            id, so the framework helper maps that to HTTP 401.
    Why:    Without this property, an attacker who exfiltrated a token
            could continue to act as the victim after the victim deleted
            their account.
    """
    deleted_user_id = _insert_user(db_connection)
    with db_connection.cursor() as cur:
        cur.execute("DELETE FROM users WHERE id = %s", (deleted_user_id,))
    db_connection.commit()

    resolved_user = users.get_by_id(deleted_user_id, db_connection)

    assert resolved_user is None
