"""Application factory for the public site API.

Tenant identifiers come from SITE_ORG_ID / SITE_SITE_ID only.  No route
declares org_id or site_id as an input, so a caller supplied value is ignored
by construction and cannot widen the result set.
"""

from __future__ import annotations

import logging
import json

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware

from app import __version__
from app.api.site import router as site_router
from app.config import ConfigError, Settings, get_settings
from app.core.cache import PublicCacheMiddleware
from app.core.envelope import fail
from app.core.ratelimit import FixedWindowLimiter, RateLimitMiddleware
from app.db import build_session_factory

logger = logging.getLogger("site_api")

API_PREFIX = "/api/site"


def build_limiter(settings: Settings) -> FixedWindowLimiter:
    client = None
    if settings.redis_url:
        import redis

        client = redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )
    return FixedWindowLimiter(
        client,
        prefix=settings.rate_limit_prefix,
        window_seconds=settings.rate_window_seconds,
    )


def create_app(
    settings: Settings | None = None,
    *,
    session_factory=None,
    limiter: FixedWindowLimiter | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    if not settings.allowed_origins or "*" in settings.allowed_origins:
        raise ConfigError("SITE_ALLOWED_ORIGINS must list explicit origins, not a wildcard")
    if session_factory is None:
        session_factory = build_session_factory(settings.database_url)
    limiter = limiter or build_limiter(settings)

    app = FastAPI(
        title="Member space - public site API",
        version=__version__,
        description=(
            "Anonymous, cacheable read API for the public website. "
            "Tenant scope is fixed by the deployment environment."
        ),
        docs_url="/api/site/docs",
        redoc_url=None,
        openapi_url="/api/site/openapi.json",
    )
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.limiter = limiter

    app.include_router(site_router, prefix=API_PREFIX)

    app.add_middleware(
        RequestBodyLimitMiddleware,
        path_prefix=API_PREFIX,
        max_bytes=settings.max_request_bytes,
    )
    # Inner to outer: cache wraps the router, the limiter counts every request
    # (including conditional 304s), CORS stays outermost so its headers are
    # present on 429 and 304 responses too.
    app.add_middleware(
        PublicCacheMiddleware,
        path_prefix=API_PREFIX,
        max_age_seconds=settings.cache_max_age_seconds,
    )
    app.add_middleware(
        RateLimitMiddleware,
        settings=settings,
        limiter=limiter,
        path_prefix=API_PREFIX,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Accept", "Content-Type", "If-None-Match"],
        expose_headers=[
            "ETag",
            "Retry-After",
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-RateLimit-Reset",
            "X-RateLimit-Degraded",
        ],
        max_age=600,
    )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        return fail(exc.status_code, str(exc.detail), headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        return fail(422, "validation failed", data={"errors": exc.errors()})

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("unhandled error on %s %s", request.method, request.url.path)
        return fail(500, "internal server error")

    return app


class RequestBodyLimitMiddleware:
    """Reject oversized write bodies before they reach the router.

    Only POST under the public prefix is affected.  A declared Content-Length
    above the cap is refused immediately; a chunked body is counted while it is
    streamed so a missing header cannot bypass the cap.
    """

    def __init__(self, app, *, path_prefix: str = "/api/site", max_bytes: int = 65536) -> None:
        self.app = app
        self._prefix = path_prefix
        self._max = max_bytes

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or not scope.get("path", "").startswith(self._prefix)
        ):
            await self.app(scope, receive, send)
            return

        for name, value in scope.get("headers", []):
            if name.lower() == b"content-length" and value.isdigit() and int(value) > self._max:
                await self._reject(send)
                return

        received = 0
        too_large = False
        sent = False

        async def limited_receive():
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._max:
                    too_large = True
                    return {"type": "http.request", "body": b"", "more_body": False}
            return message

        async def watched_send(message):
            nonlocal sent
            if too_large:
                if message["type"] == "http.response.start" and not sent:
                    await self._reject(send)
                    sent = True
                    return
                if too_large and message["type"] in ("http.response.start", "http.response.body"):
                    return
            await send(message)

        await self.app(scope, limited_receive, watched_send)

    async def _reject(self, send) -> None:
        payload = json.dumps(
            {"code": 413, "message": "request body too large", "data": {"max_bytes": self._max}}
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode("ascii")),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})
