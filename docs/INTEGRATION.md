# memoryauth — Integration Guide

## Install

```bash
pip install memorysql[auth-fastapi]
# or
pip install memorysql[auth-flask]
```

## FastAPI integration (~30 lines)

```python
import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.responses import RedirectResponse

from memoryauth import auth, ScopedMemory, User
from memoryauth.extras import fastapi as mauth_fastapi
from memoryauth.extras.fastapi import get_current_user

app = FastAPI()

# Wire the two seams once at startup.
mauth_fastapi._db_factory = lambda: psycopg.connect("postgresql://localhost/memorysql")


@app.middleware("http")
async def bind_request(request: Request, call_next):
    token = mauth_fastapi._request_var.set(request)
    try:
        return await call_next(request)
    finally:
        mauth_fastapi._request_var.reset(token)


@app.get("/auth/login")
def login() -> RedirectResponse:
    state = "store-this-server-side-and-verify-on-callback"
    return RedirectResponse(auth.create_login_url(state))


@app.get("/memories")
def list_memories(user: User = Depends(get_current_user)) -> list[dict]:
    memory = ScopedMemory(user)
    hits = memory.retrieve("recent", top_k=5)
    return [{"id": str(m.id), "content": m.content} for m in hits]
```

## Flask integration (~30 lines)

```python
import psycopg
from flask import Flask, jsonify, redirect

from memoryauth import auth, ScopedMemory
from memoryauth.extras import flask as mauth_flask
from memoryauth.extras.flask import login_required

app = Flask(__name__)

# Wire the DB factory once at startup.
mauth_flask._db_factory = lambda: psycopg.connect("postgresql://localhost/memorysql")


@app.route("/auth/login")
def login():
    state = "store-this-server-side-and-verify-on-callback"
    return redirect(auth.create_login_url(state))


@app.route("/memories")
@login_required
def list_memories(user):
    memory = ScopedMemory(user)
    hits = memory.retrieve("recent", top_k=5)
    return jsonify([{"id": str(m.id), "content": m.content} for m in hits])


if __name__ == "__main__":
    app.run()
```

## Environment variables

- `GITHUB_CLIENT_ID` — the Client ID from your GitHub OAuth App registration.
- `GITHUB_CLIENT_SECRET` — the Client Secret from the same registration.
- `GITHUB_CALLBACK_URL` — the absolute callback URL registered with GitHub (must match exactly).
- `SESSION_SECRET` — HS256 signing key for our own JWTs; must be non-empty or token issuance and verification raise `RuntimeError`.
- `MEMORYSQL_DSN` — Postgres connection string used by `_db_factory` and the underlying `memorysql` configuration.

## Database setup (one command)

```bash
psql -U memorysql -d memorysql -f migrations/0001_initial.sql && psql -U memorysql -d memorysql -f migrations/0002_auth.sql
```
