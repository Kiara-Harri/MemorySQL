"""Integration tests for `retrieve()` across all three retrieval modes.

Requires a real Postgres database (DSN in `MEMORYSQL_TEST_DSN`); skipped
otherwise via the fixtures in `conftest.py`. Uses the `MockEmbedder` so
no Mistral key is needed.

Every test inserts memories via `memorysql.add_memory()` (the public
ingest path), then calls `retrieve()`. This exercises the full
read/write round-trip end to end.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import memorysql
from memorysql.types import Memory, MemoryType, RetrievalMode


# ---------------------------------------------------------------------------
# RECENCY mode
# ---------------------------------------------------------------------------


def unit_test_recency_returns_memory_instances(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify RECENCY mode returns Memory dataclass instances.

    Tests: memorysql.retrieve(mode=RECENCY) in api.py
    Covers: return type — items in the result list are Memory dataclasses,
            not raw dicts from the SQL row factory.
    Why:    The public API contract promises typed objects; tests later
            in this file rely on attribute access (`.memory_type`,
            `.content`, etc.).
    """
    # Arrange
    memorysql.add_memory(test_user_id, "fact one", MemoryType.SEMANTIC)

    # Act
    results = memorysql.retrieve(
        "any query", test_user_id, mode=RetrievalMode.RECENCY
    )

    # Assert
    assert len(results) == 1
    assert isinstance(results[0], Memory)


def unit_test_recency_top_k_one(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify top_k=1 returns exactly one result.

    Tests: memorysql.retrieve(mode=RECENCY, top_k=1) in api.py
    Covers: LIMIT clause honours the top_k argument.
    Why:    top_k caps result-set size; downstream prompt budgets depend
            on this. A bug returning all rows would blow context windows.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "first", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "second", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "third", MemoryType.SEMANTIC)

    # Act
    results = memorysql.retrieve(
        "query", test_user_id, mode=RetrievalMode.RECENCY, top_k=1
    )

    # Assert
    assert len(results) == 1


def unit_test_recency_orders_newest_first(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify RECENCY orders results by created_at DESC.

    Tests: memorysql.retrieve(mode=RECENCY) in api.py
    Covers: ORDER BY created_at DESC — the most recently inserted memory
            appears first in the result list.
    Why:    Recency ordering is the entire reason this mode exists. If
            the order is reversed, the wrong memories get used as
            context.
    """
    # Arrange — insert in known order; later inserts have later created_at.
    memorysql.add_memory(test_user_id, "older fact", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "newer fact", MemoryType.SEMANTIC)

    # Act
    results = memorysql.retrieve(
        "query", test_user_id, mode=RetrievalMode.RECENCY, top_k=10
    )

    # Assert
    assert len(results) == 2
    assert results[0].content == "newer fact"
    assert results[1].content == "older fact"


def unit_test_recency_empty_user_returns_nothing(
    configured_db: None,
) -> None:
    """Verify RECENCY returns [] when the user has no memories.

    Tests: memorysql.retrieve(mode=RECENCY) in api.py
    Covers: empty-input edge case — a brand-new user_id with zero rows.
    Why:    The API must not raise on an empty result; calling code
            should be able to handle "no context yet" naturally.
    """
    # Arrange
    unknown_user = uuid4()

    # Act
    results = memorysql.retrieve(
        "query", unknown_user, mode=RetrievalMode.RECENCY
    )

    # Assert
    assert results == []


def unit_test_recency_filters_by_memory_type(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify the memory_type filter restricts results to that type only.

    Tests: memorysql.retrieve(mode=RECENCY, memory_type=...) in api.py
    Covers: SQL filter — passing memory_type=SEMANTIC drops EPISODIC rows.
    Why:    Some retrieval flows want only one Tulving category (e.g.
            consolidate operates on episodics only). The filter must
            actually filter.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "semantic fact", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "episodic event", MemoryType.EPISODIC)

    # Act
    results = memorysql.retrieve(
        "query",
        test_user_id,
        mode=RetrievalMode.RECENCY,
        memory_type=MemoryType.SEMANTIC,
    )

    # Assert
    assert len(results) == 1
    assert results[0].memory_type == MemoryType.SEMANTIC
    assert results[0].content == "semantic fact"


# ---------------------------------------------------------------------------
# SEMANTIC mode
# ---------------------------------------------------------------------------


def unit_test_semantic_returns_memory_list(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify SEMANTIC mode returns a list of Memory instances.

    Tests: memorysql.retrieve(mode=SEMANTIC) in api.py
    Covers: return type — list[Memory] (not list[dict]).
    Why:    Same public-contract promise as RECENCY; this confirms the
            HNSW path also flows through the row -> Memory mapper.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "fact one", MemoryType.SEMANTIC)

    # Act
    results = memorysql.retrieve(
        "fact one", test_user_id, mode=RetrievalMode.SEMANTIC
    )

    # Assert
    assert isinstance(results, list)
    assert len(results) == 1
    assert isinstance(results[0], Memory)


def unit_test_semantic_empty_user_returns_nothing(
    configured_db: None,
) -> None:
    """Verify SEMANTIC returns [] when the user has no memories.

    Tests: memorysql.retrieve(mode=SEMANTIC) in api.py
    Covers: empty-input edge case for the HNSW path.
    Why:    HNSW queries against an empty index must return [] without
            error — a flaky pgvector edge case that's worth pinning down.
    """
    # Arrange
    unknown_user = uuid4()

    # Act
    results = memorysql.retrieve(
        "anything", unknown_user, mode=RetrievalMode.SEMANTIC
    )

    # Assert
    assert results == []


def unit_test_semantic_top_k_respected(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify SEMANTIC honours the top_k argument as the result cap.

    Tests: memorysql.retrieve(mode=SEMANTIC, top_k=2) in api.py
    Covers: LIMIT clause in the semantic SQL is bound to top_k.
    Why:    Same prompt-budget concern as recency — the cap must hold.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "alpha", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "beta", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "gamma", MemoryType.SEMANTIC)

    # Act
    results = memorysql.retrieve(
        "query", test_user_id, mode=RetrievalMode.SEMANTIC, top_k=2
    )

    # Assert
    assert len(results) == 2


# ---------------------------------------------------------------------------
# HYBRID mode (default)
# ---------------------------------------------------------------------------


def unit_test_hybrid_returns_memory_list(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify HYBRID mode returns a list of Memory instances.

    Tests: memorysql.retrieve(mode=HYBRID) in api.py (default mode)
    Covers: return type for the default retrieval path.
    Why:    HYBRID is the default mode; most users hit this code path
            without specifying mode. The contract must be solid here.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "fact one", MemoryType.SEMANTIC)

    # Act
    results = memorysql.retrieve("query", test_user_id)

    # Assert
    assert isinstance(results, list)
    assert len(results) == 1
    assert isinstance(results[0], Memory)


def unit_test_hybrid_empty_user_returns_nothing(
    configured_db: None,
) -> None:
    """Verify HYBRID returns [] for a user with no memories.

    Tests: memorysql.retrieve(mode=HYBRID) in api.py
    Covers: empty-input edge case for the CTE+rerank path.
    Why:    The CTE in HybridRetriever must degrade gracefully to an
            empty outer query when there are no candidates.
    """
    # Arrange
    unknown_user = uuid4()

    # Act
    results = memorysql.retrieve(
        "anything", unknown_user, mode=RetrievalMode.HYBRID
    )

    # Assert
    assert results == []


def unit_test_hybrid_top_k_respected(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify HYBRID honours the top_k argument as the final result cap.

    Tests: memorysql.retrieve(mode=HYBRID, top_k=2) in api.py
    Covers: outer LIMIT in the rerank query is bound to top_k.
    Why:    The HNSW pool is 50; the user's top_k must still cap the
            final returned set independently of the pool size.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "alpha", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "beta", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "gamma", MemoryType.SEMANTIC)

    # Act
    results = memorysql.retrieve(
        "query", test_user_id, mode=RetrievalMode.HYBRID, top_k=2
    )

    # Assert
    assert len(results) == 2


# ---------------------------------------------------------------------------
# Return-type guarantees (cross-mode)
# ---------------------------------------------------------------------------


def unit_test_every_item_is_memory_instance(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify every element of the result is a Memory dataclass instance.

    Tests: memorysql.retrieve in api.py — _row_to_memory mapper.
    Covers: type-by-element check across multiple results.
    Why:    A regression that returns dicts mixed with Memory objects
            would type-check at the `list[Memory]` level only by accident
            and crash deep in caller code.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "alpha", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "beta", MemoryType.SEMANTIC)
    memorysql.add_memory(test_user_id, "gamma", MemoryType.SEMANTIC)

    # Act
    results = memorysql.retrieve("query", test_user_id)

    # Assert
    assert len(results) == 3
    for memory in results:
        assert isinstance(memory, Memory)


def unit_test_memory_type_is_enum(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify Memory.memory_type is a MemoryType enum, not a raw string.

    Tests: memorysql._row_to_memory in api.py
    Covers: enum coercion — the SQL string 'semantic' is converted into
            MemoryType.SEMANTIC on the dataclass.
    Why:    Callers expect to compare against the enum
            (`memory.memory_type == MemoryType.EPISODIC`); a raw string
            would silently fail every such comparison.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "fact", MemoryType.SEMANTIC)

    # Act
    results = memorysql.retrieve("query", test_user_id)

    # Assert
    assert len(results) == 1
    assert isinstance(results[0].memory_type, MemoryType)
    assert results[0].memory_type == MemoryType.SEMANTIC


# ---------------------------------------------------------------------------
# Hybrid weights
# ---------------------------------------------------------------------------


def unit_test_hybrid_weights_need_not_sum_to_one(
    configured_db: None,
    test_user_id: UUID,
) -> None:
    """Verify hybrid retrieval accepts weights that don't sum to 1.0.

    Tests: memorysql.retrieve(semantic_weight=1.0, recency_weight=0.0)
    Covers: weight-normalisation contract — weights are independent
            multipliers, not constrained to a probability simplex.
    Why:    Per iter 2 (architecture-iteration log), weights are exposed
            as raw floats; users can dial either signal up or down without
            arithmetic gymnastics. A zero recency weight is a valid
            "pure semantic" call.
    """
    # Arrange
    memorysql.add_memory(test_user_id, "fact one", MemoryType.SEMANTIC)

    # Act — should not raise
    results = memorysql.retrieve(
        "query",
        test_user_id,
        mode=RetrievalMode.HYBRID,
        semantic_weight=1.0,
        recency_weight=0.0,
    )

    # Assert
    assert isinstance(results, list)
    assert len(results) == 1
