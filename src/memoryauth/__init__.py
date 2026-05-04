"""memoryauth — security and authentication layer wrapping memorysql.

Provides GitHub OAuth login, JWT session tokens, and a `ScopedMemory`
wrapper that binds every memory operation to a verified `User`. The
public surface is deliberately small; everything else is internal.

The library is framework-agnostic. Optional FastAPI and Flask helpers
live in `memoryauth.extras` and are only imported by the user when
needed.
"""

from memoryauth import auth, users
from memoryauth.exceptions import (
    AuthenticationError,
    CSRFStateError,
    InvalidTokenError,
    MemoryAuthError,
    UserNotFoundError,
)
from memoryauth.memory import ScopedMemory
from memoryauth.types import User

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
