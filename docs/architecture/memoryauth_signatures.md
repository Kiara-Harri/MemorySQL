# memoryauth — Locked Signatures (Phase 3)

> Phase 4 implementations must match these signatures exactly.
> Parameter names, types, and exception contracts are frozen.

Date: 2026-05-04
Source files frozen against:
- `src/memoryauth/__init__.py`
- `src/memoryauth/types.py`
- `src/memoryauth/exceptions.py`
- `src/memoryauth/auth.py`
- `src/memoryauth/users.py`
- `src/memoryauth/memory.py`
- `src/memoryauth/extras/fastapi.py`
- `src/memoryauth/extras/flask.py`

## Package re-exports (`memoryauth.__init__`)

The package re-exports the names below. Phase 4 must not add or remove names from `__all__` without re-locking this document.

```python
__all__ = [
    "User",
    "MemoryAuthError",
    "AuthenticationError",
    "InvalidTokenError",
    "UserNotFoundError",
    "CSRFStateError",
    "auth",
    "users",
    "ScopedMemory",
]
```

Sub-modules re-exported as attributes: `auth`, `users`. The `memory` and `extras.*` sub-modules are NOT re-exported at package root — callers import them by full path.

---

## Module: memoryauth.types

### User

```python
@dataclass
class User:
    id: UUID
    email: str | None
    name: str | None
    created_at: datetime
    last_login_at: datetime | None
```

Fields:

| Field | Type | Default |
|---|---|---|
| `id` | `UUID` | required |
| `email` | `str \| None` | required |
| `name` | `str \| None` | required |
| `created_at` | `datetime` | required |
| `last_login_at` | `datetime \| None` | required |

**Phase 4 note:** see constraint **C5** — treat as immutable after `handle_callback` returns it.

---

## Module: memoryauth.exceptions

### Hierarchy

```
Exception
└── MemoryAuthError
    ├── AuthenticationError
    │   ├── InvalidTokenError
    │   └── CSRFStateError
    └── UserNotFoundError
```

### MemoryAuthError

```python
class MemoryAuthError(Exception): ...
```

Base exception for all `memoryauth` errors. Callers may catch this to handle any library failure broadly.

### AuthenticationError

```python
class AuthenticationError(MemoryAuthError): ...
```

Raised when OAuth flow or token verification fails.

### InvalidTokenError

```python
class InvalidTokenError(AuthenticationError): ...
```

Raised when a JWT is malformed, tampered, or expired.

### UserNotFoundError

```python
class UserNotFoundError(MemoryAuthError): ...
```

Raised when a `user_id` does not exist in the `users` table.

### CSRFStateError

```python
class CSRFStateError(AuthenticationError): ...
```

Raised when the OAuth `state` parameter does not match the expected value.

---

## Module: memoryauth.auth

### Module-level configuration

```python
GITHUB_CLIENT_ID: str       # default: os.environ.get("GITHUB_CLIENT_ID", "")
GITHUB_CLIENT_SECRET: str   # default: os.environ.get("GITHUB_CLIENT_SECRET", "")
GITHUB_CALLBACK_URL: str    # default: os.environ.get("GITHUB_CALLBACK_URL", "")
SESSION_SECRET: str | None  # default: os.environ.get("SESSION_SECRET") or None
TOKEN_EXPIRY_DAYS: int      # default: 7
```

`SESSION_SECRET` is `None` (not `""`) when unset. Tests override via `monkeypatch.setattr(auth, "SESSION_SECRET", "...")`.

### create_login_url

```python
def create_login_url(state: str) -> str: ...
```

Build the GitHub OAuth authorisation URL with our `client_id` and CSRF `state` parameter.

**Raises:** none for valid input. Implementation may raise `RuntimeError` if `GITHUB_CLIENT_ID` is unset.

### handle_callback

```python
def handle_callback(
    code: str,
    state: str,
    expected_state: str,
    conn: psycopg.Connection,
) -> User: ...
```

Verify the OAuth `state`, exchange `code` for a GitHub access token, fetch the GitHub profile, upsert into `users` + `external_identities`, and return the verified `User`.

**Raises:**
- `CSRFStateError` — when `state != expected_state`.
- `AuthenticationError` — when GitHub token exchange or profile fetch fails.
- `MemoryAuthError` — for any other library-level failure during upsert.

**Phase 4 note:** see constraint **C4** — docstring must state that the caller is responsible for invalidating the OAuth state value server-side after first use (one-time use).

### create_session_token

```python
def create_session_token(user_id: UUID) -> str: ...
```

Issue an HS256 JWT with `sub=str(user_id)`, `iat=now`, `exp=now + TOKEN_EXPIRY_DAYS`.

**Raises:**
- `RuntimeError("SESSION_SECRET not set")` — when `SESSION_SECRET` is falsy. See constraint **C1**.

**Phase 4 note:** see constraint **C1** — must check `if not auth.SESSION_SECRET` and raise `RuntimeError("SESSION_SECRET not set")` before any `jwt` call.

### verify_session_token

```python
def verify_session_token(token: str) -> dict[str, Any]: ...
```

Verify the JWT signature and expiry; return the claims dict.

**Raises:**
- `RuntimeError("SESSION_SECRET not set")` — when `SESSION_SECRET` is falsy. See constraint **C1**.
- `InvalidTokenError` — when the token is malformed, tampered, or expired.

**Phase 4 note:** see constraint **C1** — must check `if not auth.SESSION_SECRET` and raise `RuntimeError("SESSION_SECRET not set")` before any `jwt` call.

---

## Module: memoryauth.users

### get_by_id

```python
def get_by_id(user_id: UUID, conn: psycopg.Connection) -> User | None: ...
```

Fetch a user row by primary key. Returns `None` if no row matches.

**Raises:** none for missing rows (returns `None`). May propagate `psycopg` errors on connection failure.

### upsert_by_external_id

```python
def upsert_by_external_id(
    provider: str,
    external_id: str,
    email: str | None,
    name: str | None,
    conn: psycopg.Connection,
) -> User: ...
```

Insert or update `users` and `external_identities` atomically. Returns the internal `User`. Workhorse called by `auth.handle_callback`.

**Raises:** propagates `psycopg` errors. The caller controls the transaction boundary.

### delete

```python
def delete(user_id: UUID, conn: psycopg.Connection) -> None: ...
```

Delete the user. FK `ON DELETE CASCADE` removes all owned data (sessions, messages, memories, external_identities). v1.5 only.

**Raises:**
- `UserNotFoundError` — when no user row matches `user_id`.
- propagates `psycopg` errors.

---

## Module: memoryauth.memory

### ScopedMemory

```python
class ScopedMemory:
    def __init__(self, user: User) -> None: ...
```

Memory operations pre-scoped to one verified `User`. Stores the user as `self._user`. The class deliberately exposes no `user_id` parameter on any method — the caller cannot override the bound user.

#### retrieve

```python
def retrieve(
    self,
    query: str,
    *,
    mode: RetrievalMode = RetrievalMode.HYBRID,
    top_k: int = 5,
) -> list[Memory]: ...
```

Retrieve top-K memories for the bound user under the given retrieval `mode`. Delegates to `memorysql.retrieve(query, user_id=self._user.id, mode=mode, top_k=top_k)`.

`RetrievalMode` and `Memory` are imported from `memorysql.types`.

**Raises:** propagates `memorysql` errors.

#### add_memory

```python
def add_memory(
    self,
    content: str,
    memory_type: MemoryType,
    *,
    confidence: int = 1,
) -> UUID: ...
```

Insert a long-term memory under the bound user; return the new memory id. Delegates to `memorysql.add_memory(user_id=self._user.id, content=content, memory_type=memory_type, confidence=confidence)`.

`MemoryType` is imported from `memorysql.types`.

**Raises:** propagates `memorysql` errors.

#### add_message

```python
def add_message(self, session_id: UUID, role: str, content: str) -> UUID: ...
```

Append a chat turn to a session belonging to the bound user; return the new message id.

**Raises:**
- `MemoryAuthError` — when `session_id` does not exist or its `user_id` does not equal `self._user.id`. See constraint **C2**.

**Phase 4 note:** see constraint **C2** — must verify ownership of `session_id` before delegating to `memorysql.add_message`.

#### touch

```python
def touch(self, memory_id: UUID) -> None: ...
```

Mark a memory as accessed; updates `last_accessed_at` and increments `access_count`.

**Raises:**
- `MemoryAuthError` — when `memory_id` does not exist or its `user_id` does not equal `self._user.id`. See constraint **C3**.

**Phase 4 note:** see constraint **C3** — must verify ownership of `memory_id` before delegating to `memorysql.touch`.

#### end_session

```python
def end_session(self, session_id: UUID) -> None: ...
```

Mark a session as ended; sets `sessions.ended_at = NOW()`.

**Raises:**
- `MemoryAuthError` — when `session_id` does not exist or its `user_id` does not equal `self._user.id`. See constraint **C3**.

**Phase 4 note:** see constraint **C3** — must verify ownership of `session_id` before delegating to `memorysql.end_session`.

### Module exports

```python
__all__ = ["ScopedMemory", "memorysql"]
```

The wrapped `memorysql` module is re-exported from `memoryauth.memory` so `import memoryauth.memory as m; m.memorysql` resolves cleanly in Phase 4 wiring.

---

## Module: memoryauth.extras.fastapi

### get_current_user

```python
async def get_current_user() -> User: ...
```

FastAPI `Depends` helper. Verifies the JWT cookie on the incoming request and returns the authenticated `User`.

**Raises:**
- `fastapi.HTTPException(401)` — when the cookie is absent, the JWT is invalid/expired, or the user is not found.

**Phase 4 note:** `fastapi` must be imported only inside the function body so the core `memoryauth` package remains framework-free.

---

## Module: memoryauth.extras.flask

### login_required

```python
def login_required(f: Callable[..., Any]) -> Callable[..., Any]: ...
```

Flask decorator. Verifies the JWT cookie on the incoming request and passes the authenticated `User` as the first positional argument to the wrapped view.

**Raises:**
- Flask abort `401` — when the cookie is absent, the JWT is invalid/expired, or the user is not found.

**Phase 4 note:** `flask` must be imported only inside the wrapper body so the core `memoryauth` package remains framework-free.

---

## Phase 4 implementation constraints

The following constraints are SUSTAINED findings from the Phase 2.5 security review. Phase 4 implementations must satisfy them. Phase 5 tests reference these by Constraint ID.

### C1 — `SESSION_SECRET` must be checked before any JWT call

**Applies to:** `memoryauth.auth.create_session_token`, `memoryauth.auth.verify_session_token`.

**Requirement:** the first statement in each function body must be:

```python
if not auth.SESSION_SECRET:
    raise RuntimeError("SESSION_SECRET not set")
```

`pyjwt` will accept an empty string as an HS256 key, which produces effectively-unsigned tokens. The default value of `SESSION_SECRET` is `None` (not `""`); the check must reject both. The `RuntimeError` must be raised before any `jwt.encode` or `jwt.decode` call.

**Source:** Phase 2.5 review finding R11.

### C2 — `ScopedMemory.add_message` must verify session ownership

**Applies to:** `memoryauth.memory.ScopedMemory.add_message`.

**Requirement:** before delegating to `memorysql.add_message`, the implementation must execute:

```sql
SELECT user_id FROM sessions WHERE id = %(session_id)s
```

If no row is returned, or the returned `user_id != self._user.id`, raise `MemoryAuthError`. Only after the ownership check passes may the call delegate downstream.

**Source:** Phase 2.5 review finding R19.

### C3 — `ScopedMemory.touch` and `ScopedMemory.end_session` must verify target ownership

**Applies to:** `memoryauth.memory.ScopedMemory.touch`, `memoryauth.memory.ScopedMemory.end_session`.

**Requirement:** before delegating downstream, each method must verify the target ID belongs to `self._user.id`:

- `touch(memory_id)` — `SELECT user_id FROM memories WHERE id = %(memory_id)s`
- `end_session(session_id)` — `SELECT user_id FROM sessions WHERE id = %(session_id)s`

If no row is returned, or the returned `user_id != self._user.id`, raise `MemoryAuthError`. Only after the ownership check passes may the call delegate downstream.

**Source:** Phase 2.5 review finding R20.

### C4 — `handle_callback` docstring must document one-time-use of `state`

**Applies to:** `memoryauth.auth.handle_callback`.

**Requirement:** the function docstring must state that the caller is responsible for invalidating the OAuth `state` value server-side after first use. The library verifies `state == expected_state` but does not own the state store, so it cannot enforce one-time use itself. The contract is that the caller deletes / rotates the stored state after the call returns (success or failure).

**Source:** Phase 2.5 review finding on state-reuse attack surface.

### C5 — `User` dataclass must not be mutated after `handle_callback` returns

**Applies to:** all consumers of `User`, primarily `memoryauth.auth.handle_callback` and `memoryauth.memory.ScopedMemory`.

**Requirement:** after `handle_callback` returns a `User`, the object must be treated as immutable for the lifetime of the request. The dataclass is currently not `frozen=True` because `last_login_at` is set in-place during the OAuth callback flow before the object is returned to the caller; once returned, no further mutation may occur. Phase 4 should evaluate whether `frozen=True` is feasible (it requires returning a fresh `User` from `users.upsert_by_external_id` rather than mutating in place); if it is feasible, set `frozen=True`. Otherwise, document the no-mutation rule on the class.

**Source:** Phase 2.5 review on identity-mutation risk.
