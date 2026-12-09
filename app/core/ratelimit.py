"""Per-IP Redis rate limiting for the public site route group.

Fixed window: one counter per (method bucket, client IP, 60 second window).
GET and POST have independent buckets so a burst of form posts can never
starve page reads.  Redis is the shared counter; if it is unreachable the
limiter falls back to a process-local counter with the same limits instead of
removing the cap, and marks the response with X-RateLimit-Degraded: 1.  The
fallback is per worker process, so with N workers the effective ceiling is
N x limit until Redis returns.  With no Redis configured at all the same local
counter is used, so limits still apply in single-process development.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from ipaddress import ip_address, ip_network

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


def _peer_trusted(peer: str, trusted_proxies: tuple[str, ...]) -> bool:
    try:
        address = ip_address(peer)
    except ValueError:
        return False
    return any(address in ip_network(network) for network in trusted_proxies)


def client_ip(
    request: Request,
    *,
    trust_proxy_headers: bool,
    trusted_proxies: tuple[str, ...] = (),
) -> str:
    """Resolve the client IP used as the rate limit identity.

    X-Forwarded-For is only read when the immediate peer is one of the
    configured proxies; otherwise a caller could mint a fresh identity per
    request and bypass the limit by spoofing the header.
    """

    client = request.client
    peer = client.host if client is not None else "unknown"
    if trust_proxy_headers and trusted_proxies and _peer_trusted(peer, trusted_proxies):
        forwarded = request.headers.get(CLIENT_IP_HEADER)
        if forwarded:
            first = forwarded.split(",")[0].strip()
            if first:
                return first
    return peer


class FixedWindowLimiter:
    """Redis backed fixed window counter."""

    def __init__(self, client, *, prefix: str = "site:rl", window_seconds: int = 60, clock=None) -> None:
        self._client = client
        self._prefix = prefix
        self._window = window_seconds
        self._clock = clock or time.time
        self._last_degraded = False
        self._fallback = LocalWindowCounter(window_seconds=window_seconds, clock=self._clock)

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def check(self, *, bucket: str, identity: str, limit: int) -> LimitDecision:
        if self._client is None:
            self._last_degraded = True
            return self._fallback.check(bucket=bucket, identity=identity, limit=limit)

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
            logger.warning("rate limit degraded to local counter (%s)", exc.__class__.__name__)
            return self._fallback.check(bucket=bucket, identity=identity, limit=limit)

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


class LocalWindowCounter:
    """Process-local fixed window used when Redis is unavailable.

    Keeps the same limit semantics as the shared counter so an outage does not
    silently remove protection; entries expire by window id and a bounded map
    keeps memory small.
    """

    def __init__(self, *, window_seconds: int = 60, clock=None) -> None:
        self._window = window_seconds
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._counts: dict[tuple[str, str, int], int] = {}

    def check(self, *, bucket: str, identity: str, limit: int) -> LimitDecision:
        now = self._clock()
        window_id = int(now // self._window)
        key = (bucket, identity, window_id)
        with self._lock:
            if len(self._counts) > 4096:
                self._counts = {k: v for k, v in self._counts.items() if k[2] == window_id}
            count = self._counts.get(key, 0) + 1
            self._counts[key] = count
        if count > limit:
            retry_after = max(1, self._window - int(now % self._window))
            return LimitDecision(False, limit, 0, retry_after, True)
        return LimitDecision(True, limit, max(0, limit - count), 0, True)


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
        identity = client_ip(
            request,
            trust_proxy_headers=self._settings.trust_proxy_headers,
            trusted_proxies=self._settings.trusted_proxies,
        )
        decision = await run_in_threadpool(
            self._limiter.check,
            bucket=request.method.lower(),
            identity=identity,
            limit=limit,
        )

        if not decision.allowed:
            headers = {
                "Retry-After": str(decision.retry_after),
                "X-RateLimit-Limit": str(decision.limit),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(decision.retry_after),
            }
            if decision.degraded:
                headers["X-RateLimit-Degraded"] = "1"
            return fail(
                429,
                "rate limit exceeded",
                data={
                    "limit": decision.limit,
                    "window_seconds": self._settings.rate_window_seconds,
                    "retry_after_seconds": decision.retry_after,
                },
                headers=headers,
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(decision.limit)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
        if decision.degraded:
            response.headers["X-RateLimit-Degraded"] = "1"
        return response
