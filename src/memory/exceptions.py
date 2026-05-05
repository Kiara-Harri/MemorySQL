"""Typed exceptions for the memory package.

A small hierarchy — every error the library raises descends from
`MemorySQLError` so callers can catch broadly or narrowly. Matches the
error-handling discipline in the team's Python guidance: never raise
bare `Exception`; never let a third-party exception (psycopg, mistralai)
bubble out of the public API without wrapping.
"""

from __future__ import annotations


class MemorySQLError(Exception):
    """Base class for every exception raised by this library."""


class EmbedderError(MemorySQLError):
    """The configured embedder failed to produce a vector.

    Wraps transport / API errors from the user-supplied embedder so that
    callers can handle them without importing the underlying SDK's
    exception types.
    """


class MigrationError(MemorySQLError):
    """A schema migration could not be applied."""


class NotFoundError(MemorySQLError):
    """A lookup by id returned no row.

    Raised by operations that contractually require the target to exist
    (e.g. `touch(memory_id)` on an unknown id).
    """
