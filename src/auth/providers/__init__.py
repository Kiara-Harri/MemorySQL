"""OAuth providers — re-exports the GitHub provider's public surface.

Usage:
    from auth import providers

    url = providers.create_login_url(state)
    user = providers.handle_callback(code, state, expected_state, conn)
    token = providers.create_session_token(user.id)
    claims = providers.verify_session_token(token)
"""

from auth.providers.github import (
    GITHUB_CALLBACK_URL,
    GITHUB_CLIENT_ID,
    GITHUB_CLIENT_SECRET,
    SESSION_SECRET,
    TOKEN_EXPIRY_DAYS,
    create_login_url,
    create_session_token,
    handle_callback,
    verify_session_token,
)

__all__ = [
    "create_login_url",
    "handle_callback",
    "create_session_token",
    "verify_session_token",
    "GITHUB_CLIENT_ID",
    "GITHUB_CLIENT_SECRET",
    "GITHUB_CALLBACK_URL",
    "SESSION_SECRET",
    "TOKEN_EXPIRY_DAYS",
]
