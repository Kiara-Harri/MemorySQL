"""Exception hierarchy for the auth package.

Every error raised by the public API derives from `MemoryAuthError`.
Authentication-specific failures derive from `AuthenticationError`.
This lets a caller catch broadly (`except MemoryAuthError`) or narrowly
(`except InvalidTokenError`) without inventing custom error types.
"""

from __future__ import annotations


class MemoryAuthError(Exception):
    """Base exception for all auth errors."""


class AuthenticationError(MemoryAuthError):
    """Raised when OAuth flow or token verification fails."""


class InvalidTokenError(AuthenticationError):
    """Raised when a JWT is malformed, tampered, or expired."""


class UserNotFoundError(MemoryAuthError):
    """Raised when a user_id does not exist in the users table."""


class CSRFStateError(AuthenticationError):
    """Raised when the OAuth state parameter does not match."""
