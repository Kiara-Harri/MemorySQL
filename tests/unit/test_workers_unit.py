"""Unit tests for the pure-Python helpers in `memory.workers.consolidate`.

These cover the vector-maths and clustering primitives — no DB, no
embedder, no I/O. The functions are private (leading underscore) but
internal to the module; reaching in is justified because they encode
the consolidation algorithm and any drift would silently change which
memories cluster together.
"""

from __future__ import annotations

import math

from memory.workers.consolidate import (
    _average_and_normalise,
    _cluster_indices,
    _cosine_similarity,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
# Building one-hot unit vectors gives us an analytically known basis for
# orthogonality and parallelism without depending on the random embedder.


def _unit_vector_at(index: int, dim: int = 1024) -> list[float]:
    """Return a `dim`-length vector with 1.0 at `index` and 0.0 elsewhere.

    The result is by construction L2-normalised (norm == 1.0). Two such
    vectors at different indices are orthogonal (dot product == 0.0).
    """
    vector = [0.0] * dim
    vector[index] = 1.0
    return vector


# ---------------------------------------------------------------------------
# _cosine_similarity
# ---------------------------------------------------------------------------


def test_cosine_identical_unit_vectors() -> None:
    """Two identical unit vectors have cosine similarity 1.0.

    Tests:  `_cosine_similarity(v, v) == 1.0` when v is a unit vector.
    Covers: the upper-bound case of cosine similarity on
            L2-normalised inputs (the regime the workers operate in).
    Edge cases: none — clean canonical case.
    Why:    the consolidation threshold is 0.85; the upper bound is
            the reference for the threshold's meaning.
    """
    vector = _unit_vector_at(0)

    assert _cosine_similarity(vector, vector) == 1.0


def test_cosine_orthogonal_vectors_are_zero() -> None:
    """Two orthogonal unit vectors have cosine similarity 0.0.

    Tests:  `_cosine_similarity([1,0,...], [0,1,...]) == 0.0`.
    Covers: the orthogonality case — the lower-bound for "different
            enough that consolidation should not trigger".
    Edge cases: dim=1024 matches the production embedder; the test
            documents the production-aligned shape.
    Why:    if the dot product ever became elementwise-and-summed
            differently (say, with the wrong zip semantics), this
            test catches the regression.
    """
    first = _unit_vector_at(0)
    second = _unit_vector_at(1)

    assert _cosine_similarity(first, second) == 0.0


def test_cosine_known_basis_vectors() -> None:
    """Cosine similarity on the standard basis vectors at distinct indices is 0.

    Tests:  for several index pairs (0,1), (5,42), (100,1000), the
            similarity is 0.0.
    Covers: redundancy on the orthogonal case across multiple
            positions — guards against off-by-one bugs that only
            manifest at specific indices.
    Edge cases: indices near the start, middle, and end of the 1024
            dimension are probed.
    Why:    a regression that misaligned vector indices would still
            pass the (0,1) case but fail at higher indices.
    """
    pairs = [(0, 1), (5, 42), (100, 1000)]

    for left_index, right_index in pairs:
        left = _unit_vector_at(left_index)
        right = _unit_vector_at(right_index)
        assert _cosine_similarity(left, right) == 0.0


# ---------------------------------------------------------------------------
# _average_and_normalise
# ---------------------------------------------------------------------------


def test_average_single_vector_is_normalised() -> None:
    """Averaging a single unit vector yields an L2-normalised vector.

    Tests:  `sum(x**2 for x in result) ≈ 1.0`.
    Covers: the size-1 input case — averaging is a pass-through but
            the normalisation step still runs.
    Edge cases: a single input is the smallest non-empty case
            consolidation can pass to this helper.
    Why:    a regression that skipped normalisation on single-vector
            input would silently break consolidations of
            edge-of-cluster memories.
    """
    result = _average_and_normalise([_unit_vector_at(0)])

    norm_squared = sum(component * component for component in result)
    assert abs(norm_squared - 1.0) < 1e-6


def test_average_two_identical_vectors_preserves_direction() -> None:
    """Averaging two identical unit vectors yields the same unit vector.

    Tests:  the result equals the input (component-wise within float
            tolerance) and has unit norm.
    Covers: the symmetry case — averaging duplicates must not move
            the direction.
    Edge cases: the input vectors are identical so the average is
            their common value; the renormalisation is a no-op.
    Why:    consolidating two near-duplicate memories with identical
            embeddings should produce the same embedding direction.
    """
    vector = _unit_vector_at(7)

    result = _average_and_normalise([vector, vector])

    norm_squared = sum(component * component for component in result)
    assert abs(norm_squared - 1.0) < 1e-6
    for original, averaged in zip(vector, result, strict=True):
        assert abs(original - averaged) < 1e-6


def test_average_three_distinct_vectors_is_normalised() -> None:
    """The average of three distinct vectors is L2-normalised.

    Tests:  `_average_and_normalise([v1, v2, v3])` returns a vector
            whose L2 norm is 1.0 within float tolerance.
    Covers: the general post-condition — the helper always returns a
            unit vector regardless of input direction.
    Edge cases: three orthogonal one-hot vectors give a mean with
            non-unit norm before normalisation; the test confirms the
            normalisation step pulls it back to length 1.
    Why:    pgvector's HNSW index uses cosine distance and is
            optimised for unit-length inputs; a non-unit consolidation
            embedding would skew similarity computations.
    """
    vectors = [_unit_vector_at(0), _unit_vector_at(1), _unit_vector_at(2)]

    result = _average_and_normalise(vectors)

    norm = math.sqrt(sum(component * component for component in result))
    assert abs(norm - 1.0) < 1e-6


# ---------------------------------------------------------------------------
# _cluster_indices
# ---------------------------------------------------------------------------


def test_cluster_indices_groups_identical_vectors() -> None:
    """Three identical vectors form a single cluster covering all three.

    Tests:  `_cluster_indices([v, v, v], threshold=0.85)` returns one
            cluster containing the indices [0, 1, 2].
    Covers: the union-find path — every pair has similarity 1.0,
            every pair unions, all three end up in the same component.
    Edge cases: size-3 input is the smallest cluster that exercises
            the chain (0,1) and (0,2) and (1,2) without duplicates.
    Why:    the consolidation worker depends on this connected-
            components grouping; a bug that broke transitivity would
            silently fragment clusters.
    """
    vector = _unit_vector_at(0)

    clusters = _cluster_indices([vector, vector, vector], threshold=0.85)

    assert len(clusters) == 1
    assert sorted(clusters[0]) == [0, 1, 2]


def test_cluster_indices_orthogonal_vectors_no_clusters() -> None:
    """Three pairwise-orthogonal vectors produce no clusters.

    Tests:  `_cluster_indices` returns `[]` because every pair has
            similarity 0.0, far below the 0.85 threshold.
    Covers: the negative path — no pair clears the threshold, every
            index is a singleton, singletons are excluded.
    Edge cases: orthogonality at threshold 0.85 — the strict-less-
            than comparison would still exclude (similarity = 0.85
            is not "above"); we are well below either way.
    Why:    consolidation must not trigger on memories that are
            unrelated; a regression that lowered the threshold or
            inverted the comparison would falsely cluster everything.
    """
    vectors = [_unit_vector_at(0), _unit_vector_at(1), _unit_vector_at(2)]

    clusters = _cluster_indices(vectors, threshold=0.85)

    assert clusters == []


def test_cluster_indices_two_similar_one_different() -> None:
    """Two similar vectors cluster; an orthogonal third stays a singleton.

    Tests:  with v1, v2 identical and v3 orthogonal to both, the
            result is a single cluster of size 2 containing {0, 1}
            and the index 2 does not appear.
    Covers: the mixed case — the function must include only members
            connected above-threshold and exclude unrelated indices.
    Edge cases: index 2 is a singleton (size < 2) and so is filtered
            out by the final `if len(members) >= 2` guard.
    Why:    this is the canonical real-world shape for consolidation
            — most users have small clusters of duplicates among many
            unrelated memories.
    """
    similar = _unit_vector_at(0)
    different = _unit_vector_at(500)

    clusters = _cluster_indices([similar, similar, different], threshold=0.85)

    assert len(clusters) == 1
    assert sorted(clusters[0]) == [0, 1]
    assert 2 not in clusters[0]


def test_cluster_indices_empty_list_returns_empty() -> None:
    """An empty input list produces an empty list of clusters.

    Tests:  `_cluster_indices([], threshold=0.85) == []`.
    Covers: the zero-input edge case — count == 0, no loops execute,
            the empty groups dict yields an empty list.
    Edge cases: this is the smallest possible input.
    Why:    the consolidate worker passes whatever it fetched from
            the DB; if a user has no episodics, the function must
            return cleanly rather than crash on an empty range.
    """
    assert _cluster_indices([], threshold=0.85) == []


def test_cluster_indices_singleton_returns_empty() -> None:
    """A single-vector input produces no clusters (singletons excluded).

    Tests:  `_cluster_indices([v], threshold=0.85) == []`.
    Covers: the size-1 case — there are no pairs to compare, so no
            unions occur; the single index is a singleton; singletons
            are filtered out.
    Edge cases: size 1 is the boundary between "nothing to cluster"
            and "real clustering work".
    Why:    consolidation should never write a "cluster" of one — it
            would degenerate into a no-op insert. The filter on
            `len(members) >= 2` enforces this; the test pins it.
    """
    assert _cluster_indices([_unit_vector_at(0)], threshold=0.85) == []
