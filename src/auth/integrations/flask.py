"""Flask decorator: login_required.

Usage:
    from auth.integrations.flask import login_required

    @app.route("/protected")
    @login_required
    def protected_route(user):
        ...
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    import psycopg

_db_factory: Callable[[], psycopg.Connection] | None = None


def login_required(f: Callable[..., Any]) -> Callable[..., Any]:
    """Flask decorator: verify JWT cookie; pass authenticated User as first arg."""

    @functools.wraps(f)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        import flask

        from auth import providers, users

        token = flask.request.cookies.get("session")
        if not token:
            flask.abort(401)

        try:
            claims = providers.verify_session_token(token)
        except Exception:
            flask.abort(401)

        factory = _db_factory
        if factory is None:
            flask.abort(401)
            raise AssertionError  # unreachable; flask.abort raises HTTPException

        user = users.get_by_id(UUID(claims["sub"]), factory())
        if user is None:
            flask.abort(401)

        return f(user, *args, **kwargs)

    return wrapper
