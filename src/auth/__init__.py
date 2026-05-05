"""auth — security and authentication layer wrapping the memory library.

Provides GitHub OAuth login, JWT session tokens, and a `ScopedMemory`
wrapper that binds every memory operation to a verified `User`. The
public surface is deliberately small; everything else is internal.

The library is framework-agnostic. Optional FastAPI and Flask helpers
live in `auth.integrations` and are only imported by the user when needed.

Usage:
    from auth import providers, users
    from auth.memory import ScopedMemory
    from auth.types import User
"""

from auth import providers, users
from auth.exceptions import (
    AuthenticationError,
    CSRFStateError,
    InvalidTokenError,
    MemoryAuthError,
    UserNotFoundError,
)
from auth.memory import ScopedMemory
from auth.types import User

__all__ = [
    "AuthenticationError",
    "CSRFStateError",
    "InvalidTokenError",
    "MemoryAuthError",
    "ScopedMemory",
    "User",
    "UserNotFoundError",
    "providers",
    "users",
]
