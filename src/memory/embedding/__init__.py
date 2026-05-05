"""Embedding layer — Protocol definition, implementations, and provider factory.

To get the configured embedder for your environment, call `get_embedder()`.
It reads `EMBEDDING_PROVIDER` (default: "mistral") and the relevant API key
from environment variables, so you never need to hard-code the provider in
application code.

Supported providers:
    mistral  — Mistral's mistral-embed API (dim=1024), key: Embedding_Model_API
"""

from __future__ import annotations

import os

from memory.embedding.mistral import Embedder, MistralEmbedder


def get_embedder() -> Embedder:
    """Return the embedder configured by environment variables.

    Reads `EMBEDDING_PROVIDER` (default: "mistral") to select the backend,
    then reads the provider-specific API key. Raises `ValueError` for unknown
    providers so a misconfigured environment fails fast at startup.
    """
    provider = os.environ.get("EMBEDDING_PROVIDER", "mistral").lower()

    if provider == "mistral":
        api_key = os.environ.get("Embedding_Model_API")
        return MistralEmbedder(api_key=api_key)

    raise ValueError(
        f"Unknown EMBEDDING_PROVIDER={provider!r}. "
        "Supported values: 'mistral'. "
        "To use a custom embedder, instantiate it directly and pass it to configure()."
    )


__all__ = ["Embedder", "MistralEmbedder", "get_embedder"]
