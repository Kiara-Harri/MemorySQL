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

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from memoryauth.types import User


async def get_current_user() -> "User":
    """FastAPI Depends helper: verify JWT cookie and return the authenticated User."""
    raise NotImplementedError
