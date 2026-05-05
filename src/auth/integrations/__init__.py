"""Optional framework helpers — FastAPI and Flask integration glue.

Each submodule imports its framework lazily so the core package stays
framework-free. Users on other frameworks write ~5 lines themselves using
`providers.verify_session_token` and `users.get_by_id` directly.
"""
