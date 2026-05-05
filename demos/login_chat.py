"""GitHub OAuth login + memory-scoped chat demo.

Flow:
  1. Generate a CSRF state and open the GitHub OAuth URL in the browser.
  2. Catch the callback on http://localhost:8000/auth/callback.
  3. Exchange the code, upsert the user, return a verified User.
  4. Drop into an interactive chat loop scoped to that user via ScopedMemory.

Commands:
  /memories        list all stored memories for this user
  /remember <text> store text as a SEMANTIC memory
  /clear           delete all memories for this user
  /quit            end the session and exit

Required env vars:
  MEMORYSQL_TEST_DSN (or MEMORYSQL_DSN)
  GITHUB_CLIENT_ID, GITHUB_CLIENT_SECRET, GITHUB_CALLBACK_URL, SESSION_SECRET
  Embedding_Model_API   Mistral API key (used for both embeddings and chat)
"""

from __future__ import annotations

import json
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


_RECALL_TOOL = {
    "type": "function",
    "function": {
        "name": "recall_memory",
        "description": (
            "Search the user's stored facts, past events, and learned heuristics. "
            "Returns scored results (cosine similarity 0-1). "
            "Quality gate: only use results above 0.7 similarity unless none exist.\n\n"
            "CALL THIS TOOL when:\n"
            "1. The user references prior context -- 'as I mentioned', 'remember when', "
            "'what did I say about...', 'the one we discussed'.\n"
            "2. The question is personal or preference-dependent.\n"
            "3. You are about to select a tool, especially for failure-prone tasks -- "
            "file processing (PDFs, images, audio), API calls, data extraction. "
            "Past failures are stored as heuristics. Always check before tool selection.\n"
            "4. You are about to make a recommendation that could be wrong without prior context.\n"
            "5. The user corrects you or expresses frustration -- there may be procedural "
            "memory about their preferences you missed.\n\n"
            "DO NOT call this tool for: general knowledge questions, pure reasoning tasks, "
            "greetings, or if you already retrieved memories this turn.\n\n"
            "QUALITY GATE: if all results score below 0.7, treat as 'nothing relevant'."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to recall, in natural language"},
                "top_k": {"type": "integer", "default": 5, "description": "Max memories to return"},
                "memory_types": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["semantic", "episodic"]},
                    "default": ["semantic", "episodic"],
                    "description": "Filter memory types. Procedural is preloaded, not searchable here."
                }
            },
            "required": ["query"]
        }
    }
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
    print(f"  Commands  : /memories  /remember <text>  /clear  /quit")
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
        memory_id = scoped.add_memory(text, mtype)
        print(f"  Stored {mtype.value.upper()} memory")
        print(f"    id   : {memory_id}")
        print(f"    text : {text}")
    print(SEP)
    print()


def _load_procedural_context(scoped: object) -> list:
    from memoryauth.memory import ScopedMemory
    assert isinstance(scoped, ScopedMemory)
    all_memories = scoped.retrieve("", mode=RetrievalMode.RECENCY, top_k=200)
    return [m for m in all_memories if m.memory_type == MemoryType.PROCEDURAL]


def _build_system_prompt(procedural: list) -> str:
    parts = [
        "You are a helpful assistant with a persistent memory layer.",
        "",
        "RULES FOR USING MEMORY:",
        "- Never bring up past sessions or previous topics unprompted.",
        "- Use the recall_memory tool when you need context about this user.",
        "- Use memories silently: let them shape HOW you respond, not WHAT you talk about.",
        "",
    ]
    if procedural:
        parts.append("How this person prefers to be spoken to (apply immediately, silently):")
        for m in procedural:
            parts.append(f"  - {m.content}")
        parts.append("")
    else:
        parts.append("No procedural preferences stored yet.")
    return "\n".join(parts)


def _log_recall(turn_num: int, query: str, all_mem: list, above: list) -> None:
    print(f"\n  [turn {turn_num}] recall_memory called")
    print(f"    query: \"{query}\"")
    if above:
        print(f"    results: {len(above)} above threshold")
        for i, m in enumerate(above, 1):
            score_str = f", score={m.score:.2f}" if m.score is not None else ""
            print(f"      {i}. \"{m.content}\" ({m.memory_type.value}{score_str})")
        print("    decision: used in response")
    else:
        scores = ", ".join(f"{m.score:.2f}" for m in all_mem[:3] if m.score is not None)
        print(f"    results: 0 above 0.7 threshold" + (f" (candidates: {scores})" if scores else ""))
        print("    decision: ignored -- proceeded without memory")


def _execute_recall(query: str, top_k: int, memory_types_strs: list, scoped: object, turn_num: int) -> str:
    from memoryauth.memory import ScopedMemory
    from memorysql.types import MemoryType, RetrievalMode
    assert isinstance(scoped, ScopedMemory)
    all_memories = scoped.retrieve(query, mode=RetrievalMode.HYBRID, top_k=top_k)
    type_map = {"semantic": MemoryType.SEMANTIC, "episodic": MemoryType.EPISODIC}
    requested = {type_map[t] for t in memory_types_strs if t in type_map}
    memories = [m for m in all_memories if m.memory_type in requested]
    above = [m for m in memories if m.score is None or m.score >= 0.7]
    _log_recall(turn_num, query, memories, above)
    if above:
        return "\n".join(f"[{m.memory_type.value}] {m.content}" for m in above)
    return "No relevant memories found above threshold."


def _chat(
    scoped: object,
    session_id: object,
    user_input: str,
    history: list,
    client: object,
    system_prompt: str,
    turn_num: int,
) -> str:
    from mistralai.client import Mistral
    assert isinstance(client, Mistral)
    messages = [{"role": "system", "content": system_prompt}] + history + [{"role": "user", "content": user_input}]
    tool_called = False
    while True:
        response = client.chat.complete(
            model="mistral-small-latest",
            messages=messages,
            tools=[_RECALL_TOOL],
            tool_choice="auto",
        )
        msg = response.choices[0].message
        if not msg.tool_calls:
            if not tool_called:
                print(f"\n  [turn {turn_num}] no recall -- answered from general knowledge")
            reply = (msg.content or "").strip()
            history.append({"role": "user", "content": user_input})
            history.append({"role": "assistant", "content": reply})
            scoped.add_message(session_id, "user", user_input)
            scoped.add_message(session_id, "assistant", reply)
            return reply
        tool_called = True
        messages.append(msg)
        for tc in msg.tool_calls:
            if tc.function.name == "recall_memory":
                args = json.loads(tc.function.arguments)
                result = _execute_recall(
                    query=args["query"],
                    top_k=args.get("top_k", 5),
                    memory_types_strs=args.get("memory_types", ["semantic", "episodic"]),
                    scoped=scoped,
                    turn_num=turn_num,
                )
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.function.name,
                    "content": result,
                })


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

    procedural = _load_procedural_context(scoped)
    system_prompt = _build_system_prompt(procedural)
    turn_num = 0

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

        if user_input.lower() in ("/clear", "/clear-memories"):
            print(f"\n{SEP}")
            try:
                from memorysql import api as _api_ref
                conn = _api_ref._conn
                if conn is None:
                    print("  Error: DB connection not initialised.")
                else:
                    conn.rollback()
                    with conn.cursor() as cur:
                        cur.execute(
                            "DELETE FROM memories WHERE user_id = %s", (scoped._user.id,)
                        )
                        deleted = cur.rowcount
                    conn.commit()
                    print(f"  Cleared {deleted} memories. Run /memories to confirm.")
            except Exception as exc:
                print(f"  Error clearing memories: {exc}")
            print(SEP)
            print()
            continue

        turn_num += 1
        reply = _chat(scoped, session_id, user_input, history, client, system_prompt, turn_num)
        print(f"\nassistant: {reply}\n")


if __name__ == "__main__":
    main()
