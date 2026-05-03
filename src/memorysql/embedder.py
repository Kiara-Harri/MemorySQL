"""Embedder boundary — Protocol + default Mistral implementation.

Per plan §4 ("Embedder is pluggable"), MemorySQL defines a structural
Protocol with three members:

    embed(text: str) -> list[float]   # produce the vector
    dim: int                          # vector dimension (e.g. 1024)
    name: str                         # model name stamped onto every row

Any object that satisfies the Protocol can be passed in by the user.
The default implementation is `MistralEmbedder` (mistral-embed, dim=1024),
but the user is encouraged to bring their own (OpenAI, Cohere,
sentence-transformers, on-prem Ollama, ...).

Per iter 2 resolution: there is NO production cache inside this boundary.
Real user input does not repeat in production, so caching here was
speculative. A test-layer cache lives in `tests/conftest.py` instead.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Embedder(Protocol):
    """Structural type for any embedding backend.

    Three required members:
        embed(text)  -> the vector
        dim          -> vector dimension; must match the column's vector(N)
        name         -> model identifier; stamped onto memories.embedding_model

    `name` lets a future re-embed migration script detect rows whose
    stored model no longer matches the configured embedder (named as a
    future improvement in the iteration log).
    """

    dim: int
    name: str

    def embed(self, text: str) -> list[float]:
        """Return the embedding vector for `text`."""
        ...


class MistralEmbedder:
    """Default embedder backed by Mistral's `mistral-embed` API (dim=1024).

    Reads `MISTRAL_API_KEY` from the environment by default; users can
    pass an explicit api key. Phase 4 will implement `embed()` against
    the `mistralai` client.
    """

    dim: int = 1024
    name: str = "mistral-embed"

    def __init__(self, api_key: str | None = None) -> None:
        """Construct the embedder; api_key=None falls back to MISTRAL_API_KEY."""
        raise NotImplementedError("Phase 4 build")

    def embed(self, text: str) -> list[float]:
        """Embed a single string via the Mistral embeddings API."""
        raise NotImplementedError("Phase 4 build")
