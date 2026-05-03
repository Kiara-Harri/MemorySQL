"""Unit tests for `memorysql.types` — enums and frozen dataclasses.

Pure unit: no DB, no embedder, no I/O. These tests pin the public
type contract that the rest of the library and the SQL schema both
depend on. If the SQL `memory_type` enum and the Python `MemoryType`
enum drift apart, queries silently break — these tests catch that.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest

from memorysql.types import Memory, MemoryType, Message, RetrievalMode, Session


def test_memory_type_values_match_sql_enum() -> None:
    """MemoryType values are the exact strings stored in Postgres.

    Tests:  every MemoryType variant has the lowercase string value that
            the SQL `memory_type` enum (migration 0001) defines.
    Covers: SEMANTIC, EPISODIC, PROCEDURAL, OTHER — all four members.
    Edge cases: the OTHER slot is reserved for user extensions and is
            included here so a future rename triggers a test failure.
    Why:    the Python enum and the SQL enum must agree byte-for-byte.
            Drift here means INSERT statements raise on the database
            without any clear error in Python.
    """
    assert MemoryType.SEMANTIC.value == "semantic"
    assert MemoryType.EPISODIC.value == "episodic"
    assert MemoryType.PROCEDURAL.value == "procedural"
    assert MemoryType.OTHER.value == "other"


def test_retrieval_mode_values() -> None:
    """RetrievalMode exposes exactly three lowercase string variants.

    Tests:  RECENCY, SEMANTIC, HYBRID map to the strings 'recency',
            'semantic', 'hybrid' respectively.
    Covers: the full set of retrieval modes the public `retrieve()`
            function dispatches on.
    Edge cases: none — enum is closed.
    Why:    if a fourth mode is added the dispatch in `api.retrieve()`
            and the test matrix in test_api_* files must both update;
            this test is the canary.
    """
    assert RetrievalMode.RECENCY.value == "recency"
    assert RetrievalMode.SEMANTIC.value == "semantic"
    assert RetrievalMode.HYBRID.value == "hybrid"


def test_memory_type_string_round_trip() -> None:
    """Constructing MemoryType from its string value yields the enum member.

    Tests:  `MemoryType('semantic')` is `MemoryType.SEMANTIC` (and
            similarly for the other three members).
    Covers: the str-to-enum conversion the row mapper in
            `api._row_to_memory` relies on when reading SQL rows.
    Edge cases: an unknown string would raise `ValueError`; that's the
            stdlib enum contract, not asserted here.
    Why:    `MemoryType(row['memory_type'])` is the conversion at the
            DB boundary. If this round trip breaks, every Memory build
            from a row breaks.
    """
    assert MemoryType("semantic") is MemoryType.SEMANTIC
    assert MemoryType("episodic") is MemoryType.EPISODIC
    assert MemoryType("procedural") is MemoryType.PROCEDURAL
    assert MemoryType("other") is MemoryType.OTHER


def _build_memory() -> Memory:
    """Helper — construct a fully-populated Memory for frozen-checks."""
    return Memory(
        id=uuid4(),
        user_id=uuid4(),
        content="example",
        memory_type=MemoryType.SEMANTIC,
        embedding=[0.0] * 1024,
        embedding_model="mock-embedder",
        created_at=datetime.now(tz=timezone.utc),
        last_accessed_at=None,
        access_count=0,
        consolidated_into_id=None,
        consolidated_from_ids=None,
        confidence=1,
    )


def _build_session() -> Session:
    """Helper — construct a Session for frozen-checks."""
    return Session(
        id=uuid4(),
        user_id=uuid4(),
        started_at=datetime.now(tz=timezone.utc),
        ended_at=None,
        summary=None,
    )


def _build_message() -> Message:
    """Helper — construct a Message for frozen-checks."""
    return Message(
        id=uuid4(),
        session_id=uuid4(),
        role="user",
        content="hi",
        created_at=datetime.now(tz=timezone.utc),
    )


def test_memory_is_frozen() -> None:
    """Memory dataclass rejects field assignment after construction.

    Tests:  assigning to any field of a Memory instance raises
            `FrozenInstanceError`.
    Covers: the immutability guarantee that the public API depends on
            — Memory rows are read-only views of database state.
    Edge cases: only one field is probed (`content`); the frozen flag
            is set at the class level, so one is sufficient.
    Why:    Memory crosses the user boundary; mutation by callers
            must not silently desync from the database row.
    """
    memory = _build_memory()

    with pytest.raises(FrozenInstanceError):
        memory.content = "mutated"  # type: ignore[misc]


def test_session_is_frozen() -> None:
    """Session dataclass rejects field assignment after construction.

    Tests:  assigning to a field of a Session raises `FrozenInstanceError`.
    Covers: immutability for the Session type — it mirrors a row from
            the `sessions` table and must not be mutated by callers.
    Edge cases: probing one field is sufficient (frozen is class-wide).
    Why:    same rationale as Memory — read-only DB views.
    """
    session = _build_session()

    with pytest.raises(FrozenInstanceError):
        session.summary = "mutated"  # type: ignore[misc]


def test_message_is_frozen() -> None:
    """Message dataclass rejects field assignment after construction.

    Tests:  assigning to a field of a Message raises `FrozenInstanceError`.
    Covers: immutability for the Message type — mirrors a row from the
            `messages` table.
    Edge cases: probing one field is sufficient (frozen is class-wide).
    Why:    same rationale as Memory and Session.
    """
    message = _build_message()

    with pytest.raises(FrozenInstanceError):
        message.role = "assistant"  # type: ignore[misc]


def test_memory_uses_slots() -> None:
    """Memory was declared with `slots=True` — has __slots__ and no __dict__.

    Tests:  `Memory.__slots__` is defined and a Memory instance has no
            `__dict__` attribute.
    Covers: the memory-footprint optimisation `slots=True` enables; a
            Memory list of thousands of rows benefits measurably.
    Edge cases: none — slots is a class-level decision.
    Why:    Memory rows can be returned in the thousands from retrieval;
            slots eliminates the per-instance dict overhead. Regression
            here would silently bloat memory without breaking tests.
    """
    assert hasattr(Memory, "__slots__")

    memory = _build_memory()
    assert not hasattr(memory, "__dict__")


def test_session_uses_slots() -> None:
    """Session was declared with `slots=True`.

    Tests:  Session has `__slots__` and instances have no `__dict__`.
    Covers: same footprint guarantee as Memory, applied consistently.
    Edge cases: none.
    Why:    consistency check — all three domain dataclasses use slots.
    """
    assert hasattr(Session, "__slots__")
    assert not hasattr(_build_session(), "__dict__")


def test_message_uses_slots() -> None:
    """Message was declared with `slots=True`.

    Tests:  Message has `__slots__` and instances have no `__dict__`.
    Covers: same footprint guarantee as Memory, applied consistently.
    Edge cases: none.
    Why:    consistency check — all three domain dataclasses use slots.
    """
    assert hasattr(Message, "__slots__")
    assert not hasattr(_build_message(), "__dict__")


def test_memory_field_types_accepted() -> None:
    """Memory accepts the documented field types without coercion.

    Tests:  a Memory built from typical values has the expected
            attribute types (UUID, str, MemoryType, list[float], int).
    Covers: the field-type contract the database row mapper relies on.
    Edge cases: `last_accessed_at`, `consolidated_into_id`, and
            `consolidated_from_ids` are all None here — exercising the
            Optional fields.
    Why:    a regression that reorders fields or changes a type would
            break callers silently; this is the early warning.
    """
    memory = _build_memory()

    assert isinstance(memory.id, UUID)
    assert isinstance(memory.user_id, UUID)
    assert isinstance(memory.content, str)
    assert isinstance(memory.memory_type, MemoryType)
    assert isinstance(memory.embedding, list)
    assert isinstance(memory.embedding_model, str)
    assert isinstance(memory.access_count, int)
    assert memory.last_accessed_at is None
    assert memory.consolidated_into_id is None
    assert memory.consolidated_from_ids is None
