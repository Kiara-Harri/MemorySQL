"""Optional framework helpers — FastAPI and Flask integration glue.

Each submodule imports its framework lazily so the core library stays
framework-free. Users on other frameworks (Django, Starlette, aiohttp,
plain WSGI) write ~5 lines themselves using `auth.verify_session_token`
and `users.get_by_id` directly.
"""
