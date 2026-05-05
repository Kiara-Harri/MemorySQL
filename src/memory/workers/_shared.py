"""Shared internal helpers for all workers."""

from __future__ import annotations

from typing import Any

from memory.exceptions import MemorySQLError


def _state() -> tuple[Any, Any]:
    """Return the configured (connection, embedder) pair or raise.

    Raises `MemorySQLError` if `memory.configure(...)` has not been called.
    """
    from memory import api

    conn = api._conn
    embedder = api._embedder
    if conn is None or embedder is None:
        raise MemorySQLError("Call memory.configure() before using workers.")
    return conn, embedder
