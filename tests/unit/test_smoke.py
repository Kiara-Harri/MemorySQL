"""Smoke tests — the package imports cleanly.

Phase 2 deliverable: a single test that proves the public API surface
exists and is importable. Behavioural tests (round-trip, retrieval
ranking, hybrid weights) are Phase 5 deliverables per the plan's
phase-success-criteria table.
"""

from __future__ import annotations


def test_package_imports() -> None:
    """Import the public package surface without errors.

    Tests:  the `memorysql` package can be imported and exposes its
            seven public symbols (`configure` + the six core operations
            + `turn`).
    Covers: the basic "module path is valid, package is wired up
            correctly, no syntax errors in any stub" smoke check that
            every other test depends on.
    Edge cases: none — this is the import-time happy path.
    Why:    if this fails, every other test is meaningless. The function
            is named `test_package_imports` (not `unit_test_*`) so
            pytest's default collection rule discovers it. `configure`
            was added to `__all__` in Phase 4 and must be asserted here.
    """
    import memorysql

    expected = {
        "configure",
        "add_message",
        "add_memory",
        "retrieve",
        "consolidate",
        "touch",
        "end_session",
        "turn",
    }
    assert not (expected - set(memorysql.__all__))
