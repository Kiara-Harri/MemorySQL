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
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import httpx
import jwt
import psycopg

from memoryauth import users
from memoryauth.exceptions import (
    AuthenticationError,
    CSRFStateError,
    InvalidTokenError,
)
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

_GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
_GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
_GITHUB_USER_URL = "https://api.github.com/user"


def create_login_url(state: str) -> str:
    """Build the GitHub OAuth authorisation URL with our client_id and CSRF state."""
    params = {
        "client_id": GITHUB_CLIENT_ID,
        "redirect_uri": GITHUB_CALLBACK_URL,
        "state": state,
        "scope": "read:user user:email",
    }
    return f"{_GITHUB_AUTHORIZE_URL}?{urlencode(params)}"


def handle_callback(
    code: str,
    state: str,
    expected_state: str,
    conn: psycopg.Connection,
) -> User:
    """Verify state, exchange code for token, fetch profile, upsert user, return User.

    The caller is responsible for invalidating the OAuth `state` value
    server-side after this function returns (success OR failure). The library
    verifies `state == expected_state` but does not own the state store, so
    one-time-use enforcement is the caller's contract (constraint C4).
    """
    if state != expected_state:
        raise CSRFStateError("OAuth state mismatch")

    try:
        token_response = httpx.post(
            _GITHUB_TOKEN_URL,
            data={
                "client_id": GITHUB_CLIENT_ID,
                "client_secret": GITHUB_CLIENT_SECRET,
                "code": code,
            },
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise AuthenticationError(f"GitHub token exchange failed: {exc}") from exc

    token_payload = token_response.json()
    if "error" in token_payload or "access_token" not in token_payload:
        raise AuthenticationError(
            f"GitHub token exchange rejected: {token_payload.get('error', 'no access_token')}"
        )
    access_token = token_payload["access_token"]

    try:
        profile_response = httpx.get(
            _GITHUB_USER_URL,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
        )
        profile_response.raise_for_status()
    except httpx.HTTPError as exc:
        raise AuthenticationError(f"GitHub profile fetch failed: {exc}") from exc

    profile = profile_response.json()
    github_id = profile.get("id")
    if github_id is None:
        raise AuthenticationError("GitHub profile missing id")

    # access_token goes out of scope here — never stored, never returned.
    return users.upsert_by_external_id(
        provider="github",
        external_id=str(github_id),
        email=profile.get("email"),
        name=profile.get("name"),
        conn=conn,
    )


def create_session_token(user_id: UUID) -> str:
    """Issue an HS256 JWT with sub=user_id, iat=now, exp=now+TOKEN_EXPIRY_DAYS."""
    if not SESSION_SECRET:
        raise RuntimeError("SESSION_SECRET not set")

    now = datetime.now(UTC)
    return jwt.encode(
        {
            "sub": str(user_id),
            "iat": now,
            "exp": now + timedelta(days=TOKEN_EXPIRY_DAYS),
        },
        SESSION_SECRET,
        algorithm="HS256",
    )


def verify_session_token(token: str) -> dict[str, Any]:
    """Verify signature and expiry; return claims dict; raise InvalidTokenError on failure."""
    if not SESSION_SECRET:
        raise RuntimeError("SESSION_SECRET not set")

    try:
        return jwt.decode(token, SESSION_SECRET, algorithms=["HS256"])
    except jwt.ExpiredSignatureError as exc:
        raise InvalidTokenError("Token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise InvalidTokenError(f"Invalid token: {exc}") from exc
