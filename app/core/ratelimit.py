"""Per-IP Redis rate limiting for the public site route group.

Fixed window: one counter per (method bucket, client IP, 60 second window).
GET and POST have independent buckets so a burst of form posts can never
starve page reads.  If Redis is unreachable the limiter degrades open (allows
the request) and marks the response with X-RateLimit-Degraded: 1, because a
public read route must not become unavailable when its cache tier blips.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.config import Settings
from app.core.envelope import fail

logger = logging.getLogger("site_api.ratelimit")

CLIENT_IP_HEADER = "X-Forwarded-For"


@dataclass(frozen=True, slots=True)
class LimitDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int = 0
    degraded: bool = False


def client_ip(request: Request, *, trust_proxy_headers: bool) -> str:
    """Resolve the client IP used as the rate limit identity."""

    if trust_proxy_headers:
        forwarded = request.headers.get(CLIENT_IP_HEADER)
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
    client = request.client
    return client.host if client is not None else "unknown"


class FixedWindowLimiter:
    """Redis backed fixed window counter."""

    def __init__(self, client, *, prefix: str = "site:rl", window_seconds: int = 60, clock=None) -> None:
        self._client = client
        self._prefix = prefix
        self._window = window_seconds
        self._clock = clock or time.time
        self._last_degraded = False

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def check(self, *, bucket: str, identity: str, limit: int) -> LimitDecision:
        if self._client is None:
            self._last_degraded = True
            return LimitDecision(True, limit, limit, 0, True)

        now = self._clock()
        window_id = int(now // self._window)
        key = f"{self._prefix}:{bucket}:{identity}:{window_id}"
        try:
            count = int(self._client.incr(key))
            if count == 1:
                self._client.expire(key, self._window)
            ttl = int(self._client.ttl(key))
        except Exception as exc:  # pragma: no cover - exercised with a broken client
            self._last_degraded = True
            logger.warning("rate limit degraded open (%s)", exc.__class__.__name__)
            return LimitDecision(True, limit, limit, 0, True)

        if count > limit:
            retry_after = ttl if ttl > 0 else max(1, self._window - int(now % self._window))
            return LimitDecision(False, limit, 0, retry_after)
        self._last_degraded = False
        return LimitDecision(True, limit, max(0, limit - count))

    def ping(self) -> bool:
        if self._client is None:
            return False
        try:
            return bool(self._client.ping())
        except Exception:
            return False


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, settings: Settings, limiter: FixedWindowLimiter, path_prefix: str = "/api/site") -> None:
        super().__init__(app)
        self._settings = settings
        self._limiter = limiter
        self._prefix = path_prefix

    async def dispatch(self, request: Request, call_next):
        if request.method not in ("GET", "POST") or not request.url.path.startswith(self._prefix):
            return await call_next(request)

        is_get = request.method == "GET"
        limit = self._settings.get_limit_per_minute if is_get else self._settings.post_limit_per_minute
        identity = client_ip(request, trust_proxy_headers=self._settings.trust_proxy_headers)
        decision = await run_in_threadpool(
            self._limiter.check,
            bucket=request.method.lower(),
            identity=identity,
            limit=limit,
        )

        if not decision.allowed:
            return fail(
                429,
                "rate limit exceeded",
                data={
                    "limit": decision.limit,
                    "window_seconds": self._settings.rate_window_seconds,
                    "retry_after_seconds": decision.retry_after,
                },
                headers={
                    "Retry-After": str(decision.retry_after),
                    "X-RateLimit-Limit": str(decision.limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(decision.retry_after),
                },
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(decision.limit)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
        if decision.degraded:
            response.headers["X-RateLimit-Degraded"] = "1"
        return response
