"""FastAPI dependency: get_current_user.

Usage:
    from memoryauth.extras.fastapi import get_current_user
    from memoryauth.types import User

    @app.get("/protected")
    async def protected_route(user: User = Depends(get_current_user)):
        ...
"""
# Stub — implementation in Phase 4.
# Import fastapi only inside the function body to keep the core package framework-free.

from __future__ import annotations

import contextvars
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    import psycopg

    from memoryauth.types import User

# The locked signature `async def get_current_user() -> User` has no parameters,
# so FastAPI cannot inject `Request` or a DB session via the standard `Depends`
# mechanism. Two seams are exposed as module-level state for the user to wire
# at app startup (set them with `monkeypatch.setattr` in tests, or assign
# directly in app initialisation):
#
#   1. `_request_var` — a ContextVar populated by user middleware that does
#      `_request_var.set(request)` on each call so this dependency can read
#      the cookie / Authorization header.
#   2. `_db_factory` — a zero-arg callable returning a `psycopg.Connection`
#      for `users.get_by_id` lookups.
#
# These are private to keep the public API surface unchanged from the locked
# Phase 3 contract. A user-facing wiring helper can be added in a later phase
# without breaking the dependency itself.

_request_var: contextvars.ContextVar[Any] = contextvars.ContextVar("memoryauth_request")
_db_factory: Callable[[], psycopg.Connection] | None = None


async def get_current_user() -> User:
    """FastAPI Depends helper: verify JWT cookie and return the authenticated User."""
    import fastapi

    from memoryauth import auth, users

    request = _request_var.get(None)
    if request is None:
        raise fastapi.HTTPException(status_code=401, detail="No request context")

    token = request.cookies.get("session")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[len("Bearer "):]
    if not token:
        raise fastapi.HTTPException(status_code=401, detail="Missing session token")

    try:
        claims = auth.verify_session_token(token)
    except Exception as exc:
        raise fastapi.HTTPException(status_code=401, detail="Invalid session") from exc

    if _db_factory is None:
        raise fastapi.HTTPException(status_code=401, detail="DB factory not configured")

    user = users.get_by_id(UUID(claims["sub"]), _db_factory())
    if user is None:
        raise fastapi.HTTPException(status_code=401, detail="User not found")
    return user
