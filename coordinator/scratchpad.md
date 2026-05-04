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
Status: PENDING

### Phase 3 — Signatures locked
Status: PENDING

### Phase 4 — Build
Status: PENDING

### Phase 5 — Tests
Status: PENDING

### Phase 6 — Execution
Status: PENDING

### Phase 7 — Polish + demo
Status: PENDING
