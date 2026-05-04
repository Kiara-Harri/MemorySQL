"""Flask decorator: login_required.

Usage:
    from memoryauth.extras.flask import login_required

    @app.route("/protected")
    @login_required
    def protected_route(user):
        ...
"""

from __future__ import annotations

import functools
from typing import Any, Callable


def login_required(f: Callable[..., Any]) -> Callable[..., Any]:
    """Flask decorator: verify JWT cookie; pass authenticated User as first arg."""

    @functools.wraps(f)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    return wrapper
