# Auth Layer — Coordinator Scratchpad

## Resolved decisions (pre-Phase 1)

1. Wrapper API: `ScopedMemory(memory, user)` context-binding
2. JWT secret rotation: deferred to v1.5
3. Demo: seeded users (no live GitHub OAuth required for demo recording)
4. Coordinator memory backend: this file

## Package location

`src/memoryauth/` — separate importable package in the same repo and same Postgres schema as `memorysql`.

## Phase log

### Phase 1 — Architecture iteration
Status: COMPLETE (pending user approval)

Outputs:
- `docs/architecture/auth-component-diagram.md`
- `docs/architecture/auth-er-diagram.md`

Success criteria (from plan §8):
- [x] Diagrams show all three security layers (auth -> JWT middleware -> FK enforcement)
- [x] ER diagram shows `users`, `external_identities`, FK changes to `sessions` and `memories`
- [x] Public API surface committed (ScopedMemory context-binding confirmed)
- [x] Developer unfamiliar with project can describe system in one paragraph

### Phase 2 — Scaffolding
Status: COMPLETE

### Phase 2.5 — Multi-agent review
Status: COMPLETE

Ruling summary (25 findings, Reviewer → Rebuttal → Judge):
- SUSTAINED (7): R10, R11, R15, R19, R20, R24, R25
- NOTED (5): R07, R12, R13, R17, R18
- DISMISSED (13): R01–R06, R08–R09, R14, R16, R21–R23

Schema/code changes applied by Judge:
- 0002_auth.sql: pre-flight guard aborts if sessions/memories non-empty (R15)
- 0002_auth.sql: partial UNIQUE index users_email_unique WHERE email IS NOT NULL (R24)
- 0002_auth_down.sql: DROP INDEX users_email_unique before DROP TABLE users (R24)
- auth.py: SESSION_SECRET defaults to None, not "" (R11)
- memory.py: TODO ownership-verification comments on add_message/touch/end_session (R19, R20)

### Phase 3 — Signatures locked
Status: COMPLETE

Output: docs/memoryauth_signatures.md
Covers all public names across 7 modules + Phase 4 constraints C1–C5.

### Phase 4 — Build
Status: COMPLETE

All stubs implemented: auth.py, users.py, memory.py, extras/fastapi.py, extras/flask.py, types.py (frozen=True).
C1-C5 all satisfied. Connection seam for ScopedMemory ownership checks uses memorysql.api._require_configured().

### Phase 5 — Tests
Status: COMPLETE

Output: tests/test_memoryauth_security.py — 9 tests, C1-C5 + JWT replay attack surface.
5 pass without DB; 4 skip when MEMORYSQL_TEST_DSN unset (same as existing suite).

### Phase 6 — Execution
Status: COMPLETE

45 passed, 51 skipped (all skips are DSN/API-key gated, not failures).
mypy: no issues in 9 source files. ruff: all checks passed.
Fix: pyproject.toml mypy overrides for fastapi/flask optional extras.

### Phase 7 — Polish + demo
Status: COMPLETE

Outputs: VALIDATION.md (merged core+auth), INTEGRATION.md (FastAPI+Flask), README auth section, demos/auth_demo.py (4-act seeded isolation demo).
