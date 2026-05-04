"""GitHub OAuth login + memory-scoped chat demo.

Flow:
  1. Generate a CSRF state and open the GitHub OAuth URL in the browser.
  2. Catch the callback on http://localhost:8000/auth/callback.
  3. Exchange the code, upsert the user, return a verified User.
  4. Drop into an interactive chat loop scoped to that user via ScopedMemory.

Commands:
  /memories        list all stored memories for this user
  /remember <text> store text as a SEMANTIC memory
  /quit            end the session and exit

Required env vars:
  MEMORYSQL_TEST_DSN (or MEMORYSQL_DSN)
  GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET, GITHUB_CALLBACK_URL, SESSION_SECRET
  Embedding_Model_API   Mistral API key (used for both embeddings and chat)
"""

from __future__ import annotations

import os
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


def _load_dotenv() -> None:
    env_file = Path(__file__).parent.parent / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()

import memorysql
from memorysql import api as memorysql_api
from memorysql.core import IngestService
from memorysql.db import get_connection
from memorysql.types import MemoryType, RetrievalMode

from memoryauth import auth
from memoryauth.memory import ScopedMemory


SEP = "-" * 60
TYPE_LABELS = {
    MemoryType.SEMANTIC:   "SEMANTIC  ",
    MemoryType.EPISODIC:   "EPISODIC  ",
    MemoryType.PROCEDURAL: "PROCEDURAL",
}


class _MockEmbedder:
    """Deterministic 1024-dim embedder for demos without a Mistral key."""

    dim: int = 1024
    name: str = "mock-embedder"

    def embed(self, text: str) -> list[float]:
        import hashlib
        import math
        import random

        seed = int(hashlib.md5(text.encode()).hexdigest(), 16) % (2**32)
        rng = random.Random(seed)
        vec = [rng.gauss(0, 1) for _ in range(self.dim)]
        norm = math.sqrt(sum(x * x for x in vec))
        return [x / norm for x in vec]


def _require_env(name: str, fallback: str | None = None) -> str:
    value = os.environ.get(name)
    if not value and fallback:
        value = os.environ.get(fallback)
    if not value:
        missing = name if not fallback else f"{name} (or {fallback})"
        print(f"Error: {missing} is not set.")
        sys.exit(1)
    return value


def _build_embedder() -> object:
    api_key = os.environ.get("Embedding_Model_API")
    if api_key:
        from memorysql.embedder import MistralEmbedder
        return MistralEmbedder(api_key=api_key)
    return _MockEmbedder()


def _refresh_auth_module_config() -> None:
    auth.GITHUB_CLIENT_ID = os.environ.get("GITHUB_CLIENT_ID", "")
    auth.GITHUB_CLIENT_SECRET = os.environ.get("GITHUB_CLIENT_SECRET", "")
    auth.GITHUB_CALLBACK_URL = os.environ.get("GITHUB_CALLBACK_URL", "")
    auth.SESSION_SECRET = os.environ.get("SESSION_SECRET") or None


def _run_oauth_flow() -> tuple[str, str, str]:
    captured: dict[str, str] = {}
    state = secrets.token_urlsafe(32)
    login_url = auth.create_login_url(state)

    callback_url = os.environ.get("GITHUB_CALLBACK_URL", "")
    parsed = urlparse(callback_url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8000
    expected_path = parsed.path or "/auth/callback"

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (BaseHTTPRequestHandler API)
            request = urlparse(self.path)
            if request.path != expected_path:
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"not found")
                return
            params = parse_qs(request.query)
            captured["code"] = params.get("code", [""])[0]
            captured["state"] = params.get("state", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Login successful - return to terminal.")
            threading.Thread(target=self.server.shutdown, daemon=True).start()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = HTTPServer((host, port), CallbackHandler)

    print(f"\n{SEP}")
    print("  Opening browser for GitHub login...")
    print(f"  Callback : http://{host}:{port}{expected_path}")
    print(f"  If the browser does not open, visit:\n    {login_url}")
    print(SEP)
    print()

    webbrowser.open(login_url)
    server.serve_forever()
    server.server_close()

    code = captured.get("code", "")
    returned_state = captured.get("state", "")
    if not code or not returned_state:
        print("Error: callback did not include code/state.")
        sys.exit(1)

    return code, returned_state, state


def _print_header(user_label: str, embedder_name: str) -> None:
    print(f"\n{SEP}")
    print("  MemorySQL - Login + Scoped Memory Demo")
    print(SEP)
    print(f"  User      : {user_label}")
    print(f"  Embedder  : {embedder_name}")
    print(f"  Commands  : /memories  /remember <text>  /quit")
    print(SEP)
    print()


def _list_memories(scoped: ScopedMemory) -> None:
    rows = scoped.retrieve("", mode=RetrievalMode.RECENCY, top_k=200)
    print(f"\n{SEP}")
    if not rows:
        print("  No memories stored yet.")
    else:
        for mtype in (MemoryType.SEMANTIC, MemoryType.EPISODIC, MemoryType.PROCEDURAL):
            group = [m for m in rows if m.memory_type == mtype]
            if not group:
                continue
            print(f"  {TYPE_LABELS[mtype].strip()}:")
            for memory in group:
                print(f"    - {memory.content}")
    print(SEP)
    print()


def _remember(scoped: ScopedMemory, text: str, client: object) -> None:
    text = text.strip()
    print(f"\n{SEP}")
    if not text:
        print("  Usage: /remember <text>")
    else:
        from memorysql import workers

        def llm(prompt: str) -> str:
            r = client.chat.complete(  # type: ignore[union-attr]
                model="mistral-small-latest",
                messages=[{"role": "user", "content": prompt}],
            )
            return r.choices[0].message.content

        mtype = workers.classify_memory(text, llm)
        contradicting_id = workers.find_contradiction(text, scoped._user.id, mtype)
        if contradicting_id:
            workers._delete_memory(contradicting_id)
            print(f"  Replaced contradicting memory ({contradicting_id})")
        memory_id = scoped.add_memory(text, mtype)
        print(f"  Stored {mtype.value.upper()} memory")
        print(f"    id   : {memory_id}")
        print(f"    text : {text}")
    print(SEP)
    print()


def _build_system_prompt(matches: list) -> str:
    if not matches:
        return "You are a helpful assistant with a persistent memory layer. No prior memories exist for this user yet."
    lines = ["You are a helpful assistant with a persistent memory layer. Here is what you know about this user:"]
    for m in matches:
        label = TYPE_LABELS[m.memory_type].strip()
        lines.append(f"- [{label}] {m.content}")
    lines.append("\nUse this context to personalise your responses. Do not repeat the memory list back unless asked.")
    return "\n".join(lines)


def _chat(
    scoped: ScopedMemory,
    session_id: object,
    user_input: str,
    history: list,
    client: object,
) -> str:
    matches = scoped.retrieve(user_input, mode=RetrievalMode.HYBRID, top_k=5)
    if matches:
        labels = ", ".join(TYPE_LABELS[m.memory_type].strip() for m in matches)
        print(f"\n  [memory]  {len(matches)} relevant memories ({labels})")
    else:
        print("\n  [memory]  no prior memories")

    system = _build_system_prompt(matches)
    history.append({"role": "user", "content": user_input})

    response = client.chat.complete(
        model="mistral-small-latest",
        messages=[{"role": "system", "content": system}] + history,
    )
    reply = response.choices[0].message.content
    history.append({"role": "assistant", "content": reply})

    scoped.add_message(session_id, "user", user_input)
    scoped.add_message(session_id, "assistant", reply)

    return reply


def main() -> None:
    dsn = _require_env("MEMORYSQL_TEST_DSN", fallback="MEMORYSQL_DSN")
    _require_env("GITHUB_CLIENT_ID")
    _require_env("GITHUB_CLIENT_SECRET")
    _require_env("GITHUB_CALLBACK_URL")
    _require_env("SESSION_SECRET")
    mistral_key = _require_env("Embedding_Model_API")

    _refresh_auth_module_config()

    embedder = _build_embedder()
    memorysql.configure(dsn=dsn, embedder=embedder)

    auth_conn = get_connection(dsn)
    auth_conn.autocommit = True

    code, returned_state, expected_state = _run_oauth_flow()

    try:
        user = auth.handle_callback(
            code=code,
            state=returned_state,
            expected_state=expected_state,
            conn=auth_conn,
        )
    except Exception as exc:
        print(f"\nLogin failed: {exc}")
        sys.exit(1)

    user_label = user.name or user.email or str(user.id)
    print(f"\nLogged in as {user_label}")

    from mistralai.client import Mistral
    client = Mistral(api_key=mistral_key)

    scoped = ScopedMemory(user)
    session_id = IngestService(memorysql_api._conn, memorysql_api._embedder).insert_session(user.id)

    _print_header(user_label, embedder.name)

    history: list[dict] = []

    while True:
        try:
            user_input = input("you: ").strip()
        except (EOFError, KeyboardInterrupt):
            user_input = "/quit"

        if not user_input:
            continue

        if user_input.lower() == "/quit":
            print(f"\n{SEP}")
            print("  End of session - extracting memories...")
            print(SEP)

            def llm(prompt: str) -> str:
                r = client.chat.complete(
                    model="mistral-small-latest",
                    messages=[{"role": "user", "content": prompt}],
                )
                return r.choices[0].message.content

            scoped.end_session(session_id)
            from memorysql import workers
            new_ids = workers.extract_memories(session_id, llm)
            if new_ids:
                print(f"  {len(new_ids)} new memories stored.")
            else:
                print("  Nothing new worth storing from this session.")
            print(f"\n  Session saved. Log in again to continue with these memories.")
            print(SEP)
            break

        if user_input.lower() == "/memories":
            _list_memories(scoped)
            continue

        if user_input.lower().startswith("/remember"):
            payload = user_input[len("/remember"):].strip()
            _remember(scoped, payload, client)
            continue

        reply = _chat(scoped, session_id, user_input, history, client)
        print(f"\nassistant: {reply}\n")


if __name__ == "__main__":
    main()
