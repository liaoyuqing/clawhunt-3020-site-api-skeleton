"""Strong ETag and public cache headers for anonymous GET responses.

The validator covers the full representation: the response media type plus the
exact bytes that would be sent, hashed with SHA-256 and truncated to 32 hex
characters.  Two responses only share a validator when both the media type and
the payload bytes match; any change to tenant filtering or field content
changes it.  A matching If-None-Match yields 304 with no body.
"""

from __future__ import annotations

import hashlib
import logging

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger("site_api.cache")


def build_etag(body: bytes, media_type: str = "application/json") -> str:
    """Return a strong ETag for the media type and representation bytes."""

    digest = hashlib.sha256(media_type.encode("utf-8") + b"\n" + body).hexdigest()
    return '"' + digest[:32] + '"'


def etag_matches(header_value: str | None, etag: str) -> bool:
    """If-None-Match comparison, tolerating weak prefixes and lists."""

    if not header_value:
        return False
    for candidate in header_value.split(","):
        token = candidate.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == etag:
            return True
    return False


class PublicCacheMiddleware(BaseHTTPMiddleware):
    """Attach Cache-Control and ETag to successful GET responses."""

    def __init__(self, app, *, path_prefix: str = "/api/site", max_age_seconds: int = 300) -> None:
        super().__init__(app)
        self._prefix = path_prefix
        self._max_age = max_age_seconds

    async def dispatch(self, request: Request, call_next):
        if request.method != "GET" or not request.url.path.startswith(self._prefix):
            return await call_next(request)

        response = await call_next(request)
        if response.status_code != 200:
            return response

        body = b"".join([chunk async for chunk in response.body_iterator])
        etag = build_etag(body, response.media_type or "application/json")
        cache_control = f"public, max-age={self._max_age}"

        if etag_matches(request.headers.get("if-none-match"), etag):
            return Response(
                status_code=304,
                headers={"ETag": etag, "Cache-Control": cache_control},
            )

        headers = dict(response.headers)
        headers.pop("content-length", None)
        headers["ETag"] = etag
        headers["Cache-Control"] = cache_control
        return Response(
            content=body,
            status_code=200,
            headers=headers,
            media_type=response.media_type,
            background=response.background,
        )
