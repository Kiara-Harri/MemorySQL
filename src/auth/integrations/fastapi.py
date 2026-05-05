"""FastAPI dependency: get_current_user.

Usage:
    from auth.integrations.fastapi import get_current_user
    from auth.types import User

    @app.get("/protected")
    async def protected_route(user: User = Depends(get_current_user)):
        ...
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    import psycopg

    from auth.types import User

_request_var: contextvars.ContextVar[Any] = contextvars.ContextVar("auth_request")
_db_factory: Callable[[], psycopg.Connection] | None = None


async def get_current_user() -> User:
    """FastAPI Depends helper: verify JWT cookie and return the authenticated User."""
    import fastapi

    from auth import providers, users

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
        claims = providers.verify_session_token(token)
    except Exception as exc:
        raise fastapi.HTTPException(status_code=401, detail="Invalid session") from exc

    if _db_factory is None:
        raise fastapi.HTTPException(status_code=401, detail="DB factory not configured")

    user = users.get_by_id(UUID(claims["sub"]), _db_factory())
    if user is None:
        raise fastapi.HTTPException(status_code=401, detail="User not found")
    return user
