"""Unit tests for `memorysql.embedder` — Protocol + MistralEmbedder + MockEmbedder.

No live API calls. The Mistral SDK client is constructed with a dummy
key (the SDK does not validate the key on construction — it is only
sent on `embeddings.create(...)`). Where the env var is required, we
clear it via `monkeypatch` to assert the EmbedderError path.
"""

from __future__ import annotations

import pytest

from memorysql.embedder import Embedder, MistralEmbedder
from memorysql.exceptions import EmbedderError


# ---------------------------------------------------------------------------
# Protocol conformance
# ---------------------------------------------------------------------------


def test_mock_embedder_satisfies_protocol(mock_embedder: object) -> None:
    """MockEmbedder structurally satisfies the Embedder Protocol.

    Tests:  `isinstance(mock_embedder, Embedder)` is True.
    Covers: the runtime_checkable Protocol contract — anything with
            `embed`, `dim`, and `name` should pass.
    Edge cases: relies on the conftest fixture being a fresh instance.
    Why:    the public API takes any Embedder; if MockEmbedder ever
            stops conforming, the entire test suite degrades.
    """
    assert isinstance(mock_embedder, Embedder)


def test_object_with_all_members_satisfies_protocol() -> None:
    """An ad-hoc object with embed/dim/name passes isinstance(Embedder).

    Tests:  a minimal class declaring `dim`, `name`, and `embed(text)`
            is recognised as an Embedder at runtime.
    Covers: the Protocol's structural-typing promise that users can
            bring their own embedder without inheriting from anything.
    Edge cases: none — the bare-minimum surface is exercised.
    Why:    plug-and-play embedders are a headline feature; this test
            pins the contract that "three members are enough".
    """

    class _StubEmbedder:
        dim: int = 8
        name: str = "stub"

        def embed(self, text: str) -> list[float]:
            return [0.0] * self.dim

    assert isinstance(_StubEmbedder(), Embedder)


def test_object_missing_embed_fails_protocol() -> None:
    """An object missing `embed` does NOT pass isinstance(Embedder).

    Tests:  a class with `dim` and `name` but no `embed` method fails
            the runtime Protocol check.
    Covers: the negative path of the structural-typing contract — an
            incomplete shape is rejected.
    Edge cases: only `embed` is omitted; the other members are present
            so the test exercises the precise missing-method case.
    Why:    if the Protocol silently accepted half-implemented
            embedders, every downstream call to `.embed()` would crash
            at runtime instead of at configure time.
    """

    class _Incomplete:
        dim: int = 8
        name: str = "stub"

    assert not isinstance(_Incomplete(), Embedder)


# ---------------------------------------------------------------------------
# MistralEmbedder construction
# ---------------------------------------------------------------------------


def test_mistral_embedder_constructs_with_explicit_key() -> None:
    """MistralEmbedder(api_key='dummy') does not raise on construction.

    Tests:  passing an explicit api_key bypasses the env-var check and
            constructs the underlying SDK client.
    Covers: the happy path of the constructor — the SDK does not
            validate the key on construction; it is only used when
            `embed()` calls the API.
    Edge cases: none — this is the explicit-key happy path.
    Why:    the constructor is run during `configure(...)`; if a dummy
            value crashes here, downstream code can never run offline.
    """
    embedder = MistralEmbedder(api_key="dummy")

    assert embedder.dim == 1024
    assert embedder.name == "mistral-embed"


def test_mistral_embedder_raises_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """MistralEmbedder() without api_key or env var raises EmbedderError.

    Tests:  with `Embedding_Model_API` unset and no api_key argument, the
            constructor raises `EmbedderError`.
    Covers: the "fail fast at configure time" guard — better a clear
            error at startup than a silent NoneType crash later.
    Edge cases: monkeypatch deletes the env var to ensure the
            assertion holds even on developer machines with the key set.
    Why:    pins the documented behaviour from the constructor's
            docstring; regression would surface as a TypeError deep in
            the SDK rather than a typed MemorySQL exception.
    """
    monkeypatch.delenv("Embedding_Model_API", raising=False)

    with pytest.raises(EmbedderError):
        MistralEmbedder(api_key=None)


def test_mistral_embedder_satisfies_protocol() -> None:
    """A MistralEmbedder constructed with a dummy key satisfies Embedder.

    Tests:  `isinstance(MistralEmbedder(api_key='dummy'), Embedder)`.
    Covers: the default embedder shipped with MemorySQL conforms to
            its own Protocol — without a live API call.
    Edge cases: the dummy key is never validated; we never call embed.
    Why:    a regression that drops one of the three Protocol members
            from MistralEmbedder would break `configure(embedder=...)`.
    """
    embedder = MistralEmbedder(api_key="dummy")

    assert isinstance(embedder, Embedder)


# ---------------------------------------------------------------------------
# MockEmbedder behaviour
# ---------------------------------------------------------------------------


def test_mock_embedder_dim_is_1024(mock_embedder: object) -> None:
    """MockEmbedder reports the same dimension as the production default.

    Tests:  `mock_embedder.dim == 1024`.
    Covers: the contract that test embeddings are interchangeable with
            production embeddings dimensionally.
    Edge cases: none.
    Why:    the SQL `vector(1024)` column is fixed; a mismatched dim
            would make every database insert fail in tests.
    """
    assert mock_embedder.dim == 1024  # type: ignore[attr-defined]


def test_mock_embedder_name(mock_embedder: object) -> None:
    """MockEmbedder reports a stable model name.

    Tests:  `mock_embedder.name == 'mock-embedder'`.
    Covers: the `embedding_model` column is stamped with this string,
            so any test that asserts on the column depends on it.
    Edge cases: none.
    Why:    a rename would silently break assertions across the suite.
    """
    assert mock_embedder.name == "mock-embedder"  # type: ignore[attr-defined]


def test_mock_embedder_returns_1024_floats(mock_embedder: object) -> None:
    """MockEmbedder.embed('hello') returns a 1024-element list of floats.

    Tests:  the returned list has length 1024 and every element is a
            float.
    Covers: the structural contract — pgvector requires a list of
            floats, not numpy arrays or tuples.
    Edge cases: a single-word input is enough; the implementation does
            not branch on length.
    Why:    if the embed method ever returns a tuple or a numpy array,
            psycopg's pgvector adapter will reject the parameter.
    """
    vector = mock_embedder.embed("hello")  # type: ignore[attr-defined]

    assert isinstance(vector, list)
    assert len(vector) == 1024
    assert all(isinstance(component, float) for component in vector)


def test_mock_embedder_is_l2_normalised(mock_embedder: object) -> None:
    """MockEmbedder vectors have L2 norm 1.0 (within float tolerance).

    Tests:  `sum(x**2 for x in vec) ≈ 1.0` for the embedding of
            'normalisation-check'.
    Covers: the L2-normalisation property the workers' cosine-as-dot
            optimisation depends on.
    Edge cases: the implementation guards against zero-norm input by
            construction (gaussian draws are non-degenerate); not
            asserted here.
    Why:    `_cosine_similarity` in workers is a plain dot product on
            the assumption that vectors are unit-length. A regression
            in the mock would silently invalidate every retrieval test.
    """
    vector = mock_embedder.embed("normalisation-check")  # type: ignore[attr-defined]

    norm_squared = sum(component * component for component in vector)
    assert abs(norm_squared - 1.0) < 1e-6


def test_mock_embedder_is_deterministic(mock_embedder: object) -> None:
    """MockEmbedder.embed(text) is identical across calls for the same text.

    Tests:  two calls with the same input string return identical
            lists.
    Covers: the determinism property the test fixture's contract
            promises — same text yields same vector across the suite.
    Edge cases: none — determinism is a class-level property.
    Why:    flaky retrieval tests are the worst kind. Determinism here
            means a test failure points at production code, not at the
            embedder fixture.
    """
    first = mock_embedder.embed("identical-text")  # type: ignore[attr-defined]
    second = mock_embedder.embed("identical-text")  # type: ignore[attr-defined]

    assert first == second
