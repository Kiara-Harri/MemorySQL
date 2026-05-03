"""Smoke tests — the package imports cleanly.

Phase 2 deliverable: a single test that proves the public API surface
exists and is importable. Behavioural tests (round-trip, retrieval
ranking, hybrid weights) are Phase 5 deliverables per the plan's
phase-success-criteria table.
"""

from __future__ import annotations


def unit_test_package_imports() -> None:
    """Import the public package surface without errors.

    Tests:  the `memorysql` package can be imported and exposes its six
            public operations plus `turn`.
    Covers: the basic "module path is valid, package is wired up
            correctly, no syntax errors in any stub" smoke check that
            every other test depends on.
    Edge cases: none — this is the import-time happy path.
    Why:    if this fails, every other test is meaningless. Phase 2
            scaffolding is judged in part on this passing.
    """
    import memorysql

    expected = {
        "add_message",
        "add_memory",
        "retrieve",
        "consolidate",
        "touch",
        "end_session",
        "turn",
    }
    exported = set(memorysql.__all__)

    missing = expected - exported
    assert not missing, f"public API missing: {missing}"
