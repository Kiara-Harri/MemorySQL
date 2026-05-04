"""GitHub OAuth flow + JWT session token issuance and verification.

The four operations form the v1 authentication surface:

  - create_login_url      generate the GitHub authorisation URL
  - handle_callback       complete the OAuth round-trip and upsert the user
  - create_session_token  issue our own HS256 JWT (NOT GitHub's token)
  - verify_session_token  verify signature + expiry; raise on failure

GitHub's access token is never exposed to the application — we use it
once inside `handle_callback` to fetch the GitHub profile, then discard
it and issue our own JWT signed with `SESSION_SECRET`. From that point
on, all authentication is stateless and self-contained.

Implementations stubbed in Phase 2; wired in Phase 4.
"""

from __future__ import annotations

import os
from typing import Any
from uuid import UUID

import psycopg

from memoryauth.types import User

# ---------------------------------------------------------------------------
# Module-level configuration — populated from environment, not hardcoded.
# ---------------------------------------------------------------------------
# These are read once at import time. In Phase 4, `handle_callback` and the
# token helpers consume them via the names below. Tests override with
# `monkeypatch.setattr(auth, "SESSION_SECRET", "...")`.

GITHUB_CLIENT_ID: str = os.environ.get("GITHUB_CLIENT_ID", "")
GITHUB_CLIENT_SECRET: str = os.environ.get("GITHUB_CLIENT_SECRET", "")
GITHUB_CALLBACK_URL: str = os.environ.get("GITHUB_CALLBACK_URL", "")
# Phase 2.5 review (R11): default is None, not "". HS256 with an empty string
# is effectively unsigned. Phase 4 implementations of create_session_token and
# verify_session_token must check `if not SESSION_SECRET` and raise RuntimeError
# before any jwt call. Tests override with monkeypatch.setattr(auth, "SESSION_SECRET", "...").
SESSION_SECRET: str | None = os.environ.get("SESSION_SECRET") or None
TOKEN_EXPIRY_DAYS: int = 7


def create_login_url(state: str) -> str:
    """Build the GitHub OAuth authorisation URL with our client_id and CSRF state."""
    raise NotImplementedError


def handle_callback(
    code: str,
    state: str,
    expected_state: str,
    conn: psycopg.Connection,
) -> User:
    """Verify state, exchange code for token, fetch profile, upsert user, return User."""
    raise NotImplementedError


def create_session_token(user_id: UUID) -> str:
    """Issue an HS256 JWT with sub=user_id, iat=now, exp=now+TOKEN_EXPIRY_DAYS."""
    raise NotImplementedError


def verify_session_token(token: str) -> dict[str, Any]:
    """Verify signature and expiry; return claims dict; raise InvalidTokenError on failure."""
    raise NotImplementedError
