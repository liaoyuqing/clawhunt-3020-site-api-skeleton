"""Application factory for the public site API.

Tenant identifiers come from SITE_ORG_ID / SITE_SITE_ID only.  No route
declares org_id or site_id as an input, so a caller supplied value is ignored
by construction and cannot widen the result set.
"""

from __future__ import annotations

import logging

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
