"""ASGI entry point: uvicorn app.asgi:app.

Configuration is read from the environment at import time so a missing or
malformed variable fails the process immediately instead of at first request.
"""

from __future__ import annotations

from app.main import create_app

app = create_app()
