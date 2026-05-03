"""Integration tests for the worker callables: dedupe_check, evict, consolidate.

The MockEmbedder is deterministic: identical text => identical vector =>
cosine distance 0 => similarity 1.0. That property is what makes these
integration tests possible without a real embedding API.

Requires a real Postgres database (DSN in `MEMORYSQL_TEST_DSN`); skipped
otherwise via the fixtures in `conftest.py`.
"""

from __future__ import annotations

from uuid import UUID

import memorysql
from memorysql import workers
from memorysql.types import MemoryType


# ---------------------------------------------------------------------------
# dedupe_check
# ---------------------------------------------------------------------------


def unit_test_dedupe_returns_false_when_empty(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify dedupe_check returns False for a user with no memories.

    Tests: memorysql.workers.dedupe_check
    Covers: empty-input edge case — no candidates means no near-duplicate.
    Why:    Pre-insert dedupe is the gate that prevents ingestion blow-up;
            it must fall through cleanly on a cold start.
    """
    # Act
    is_duplicate = workers.dedupe_check("anything", test_user_id)

    # Assert
    assert is_duplicate is False


def unit_test_dedupe_detects_identical_content(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify dedupe_check returns True when identical content already exists.

    Tests: memorysql.workers.dedupe_check
    Covers: positive detection — same string twice => MockEmbedder yields
            the same vector => cosine distance 0 < threshold 0.1 => True.
    Why:    Catches the "user just inserted X, here's X again" hot path;
            without this gate the memory store fills with duplicates.
    """
    # Arrange
    memorysql.add_memory(
        test_user_id, "Paris is the capital of France", MemoryType.SEMANTIC
    )

    # Act
    is_duplicate = workers.dedupe_check(
        "Paris is the capital of France", test_user_id
    )

    # Assert
    assert is_duplicate is True


def unit_test_dedupe_ignores_different_content(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify dedupe_check returns False for genuinely different content.

    Tests: memorysql.workers.dedupe_check
    Covers: negative detection — distinct strings hash to distinct
            MockEmbedder vectors with cosine distance >> 0.1 => False.
    Why:    A trigger-happy dedupe that rejects different content would
            destroy ingest. The threshold (0.1) and the embedder's
            collision behaviour together must allow distinct concepts
            through.
    """
    # Arrange
    memorysql.add_memory(
        test_user_id,
        "Paris is the capital of France",
        MemoryType.SEMANTIC,
    )

    # Act
    is_duplicate = workers.dedupe_check(
        "the speed of light is 299792458 m/s", test_user_id
    )

    # Assert
    assert is_duplicate is False


# ---------------------------------------------------------------------------
# evict
# ---------------------------------------------------------------------------


def unit_test_evict_moves_old_untouched_memory(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify evict() moves stale memories to deleted_memories and removes them.

    Tests: memorysql.workers.evict
    Covers: full eviction path — a memory with NULL last_accessed_at and
            created_at older than 30 days is moved to deleted_memories
            (deletion_reason='eviction') and deleted from memories.
    Why:    The whole point of evict() is to clean stale rows; this is
            the canonical happy-path scenario the worker exists to handle.
    """
    # Arrange — insert, then directly backdate created_at to simulate
    # a stale memory. Direct SQL is the only way to make a row "old"
    # without waiting 30 real days; this is a deliberate test fixture.
    memory_id = memorysql.add_memory(
        test_user_id, "old fact", MemoryType.SEMANTIC
    )
    with db_connection.cursor() as cur:
        cur.execute(
            "UPDATE memories SET created_at = NOW() - INTERVAL '31 days' "
            "WHERE id = %s",
            (memory_id,),
        )
    db_connection.commit()

    # Act
    moved_count = workers.evict()

    # Assert — moved count is 1, original row is gone, audit row exists.
    assert moved_count == 1

    with db_connection.cursor() as cur:
        cur.execute("SELECT 1 FROM memories WHERE id = %s", (memory_id,))
        memory_row = cur.fetchone()
        cur.execute(
            "SELECT deletion_reason FROM deleted_memories WHERE id = %s",
            (memory_id,),
        )
        audit_row = cur.fetchone()

    assert memory_row is None
    assert audit_row is not None
    assert audit_row[0] == "eviction"


def unit_test_evict_skips_recent_memory(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify evict() does NOT move a memory created moments ago.

    Tests: memorysql.workers.evict
    Covers: age-filter correctness — created_at is NOT older than 30 days,
            so the row stays in `memories` and evict() returns 0.
    Why:    Eviction must be conservative; a regression that evicted
            fresh rows would silently destroy useful data.
    """
    # Arrange
    memory_id = memorysql.add_memory(
        test_user_id, "fresh fact", MemoryType.SEMANTIC
    )

    # Act
    moved_count = workers.evict()

    # Assert
    assert moved_count == 0

    with db_connection.cursor() as cur:
        cur.execute("SELECT 1 FROM memories WHERE id = %s", (memory_id,))
        row = cur.fetchone()
    assert row is not None


def unit_test_evict_skips_touched_memory(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify evict() does NOT move a touched memory even when old.

    Tests: memorysql.workers.evict
    Covers: NULL filter correctness — touch() sets last_accessed_at, so
            the eviction filter (`WHERE last_accessed_at IS NULL ...`)
            excludes the row even after backdating created_at.
    Why:    "Once-touched-forever" is the deliberate iter 2 semantics;
            eviction must respect it, otherwise active memories get
            deleted just for being old.
    """
    # Arrange — insert, touch, then backdate created_at to simulate a
    # memory that has been accessed but is also old. Direct SQL backdates
    # the row exactly as in the canonical eviction test above.
    memory_id = memorysql.add_memory(
        test_user_id, "touched-but-old fact", MemoryType.SEMANTIC
    )
    memorysql.touch(memory_id)
    with db_connection.cursor() as cur:
        cur.execute(
            "UPDATE memories SET created_at = NOW() - INTERVAL '31 days' "
            "WHERE id = %s",
            (memory_id,),
        )
    db_connection.commit()

    # Act
    moved_count = workers.evict()

    # Assert
    assert moved_count == 0

    with db_connection.cursor() as cur:
        cur.execute("SELECT 1 FROM memories WHERE id = %s", (memory_id,))
        row = cur.fetchone()
    assert row is not None


# ---------------------------------------------------------------------------
# consolidate
# ---------------------------------------------------------------------------


def unit_test_consolidate_skips_when_below_two(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify consolidate returns [] when fewer than 2 episodics exist.

    Tests: memorysql.workers.consolidate
    Covers: short-circuit — len(rows) < 2 returns the empty list before
            any clustering work.
    Why:    Consolidation needs at least two candidates to form a cluster;
            running the O(m^2) machinery on one row is wasted effort and
            risks an empty-cluster bug downstream.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "single event", MemoryType.EPISODIC)

    # Act
    new_ids = workers.consolidate(test_user_id)

    # Assert
    assert new_ids == []


def unit_test_consolidate_clusters_identical_episodics(
    configured_db: None,
    test_user_id: UUID,
    db_connection,
) -> None:
    """Verify two identical-content episodics cluster into one semantic memory.

    Tests: memorysql.workers.consolidate
    Covers: full consolidation path — two episodics with identical text
            yield identical MockEmbedder vectors, cosine similarity 1.0,
            which exceeds the 0.85 threshold. Result: one new SEMANTIC
            memory whose `consolidated_from_ids` references both sources,
            and both source episodics have `consolidated_into_id` set.
    Why:    This is the canonical "two near-duplicate facts collapse
            into one stable belief" behaviour the worker exists to
            produce. Catches regressions in clustering, write, and
            back-pointer update.
    """
    # Arrange — two identical episodics produce identical mock vectors.
    first_id = memorysql.add_memory(
        test_user_id, "the cat sat on the mat", MemoryType.EPISODIC
    )
    second_id = memorysql.add_memory(
        test_user_id, "the cat sat on the mat", MemoryType.EPISODIC
    )

    # Act
    new_ids = workers.consolidate(test_user_id)

    # Assert — exactly one new SEMANTIC memory, both sources back-linked.
    assert len(new_ids) == 1
    new_semantic_id = new_ids[0]
    assert isinstance(new_semantic_id, UUID)

    with db_connection.cursor() as cur:
        cur.execute(
            "SELECT memory_type FROM memories WHERE id = %s",
            (new_semantic_id,),
        )
        new_row = cur.fetchone()
        cur.execute(
            "SELECT consolidated_into_id FROM memories WHERE id = %s",
            (first_id,),
        )
        first_link = cur.fetchone()
        cur.execute(
            "SELECT consolidated_into_id FROM memories WHERE id = %s",
            (second_id,),
        )
        second_link = cur.fetchone()

    assert new_row is not None
    assert new_row[0] == "semantic"
    assert first_link is not None
    assert first_link[0] == new_semantic_id
    assert second_link is not None
    assert second_link[0] == new_semantic_id
