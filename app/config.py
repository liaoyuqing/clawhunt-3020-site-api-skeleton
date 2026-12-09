"""Runtime configuration.

Every value is read from the process environment at start-up; nothing is
hard-coded and no secret is ever written to the repository.  Unknown or
malformed values fail fast with ConfigError instead of silently falling back
to an insecure default.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import ip_network
from urllib.parse import urlsplit
from uuid import UUID


class ConfigError(RuntimeError):
    """Raised when the environment cannot produce a usable configuration."""


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"environment variable {name} is required")
    return value


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:  # pragma: no cover - defensive
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be positive, got {value}")
    return value


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be a boolean, got {raw!r}")


def parse_origin_list(raw: str) -> tuple[str, ...]:
    """Split a comma separated origin list and reject unsafe entries.

    A trailing slash is stripped because browsers send the bare origin in the
    Origin header.  A wildcard is rejected on purpose: this route group must
    never be exposed to every origin by accident.
    """

    origins: list[str] = []
    for part in raw.split(","):
        origin = part.strip().rstrip("/")
        if not origin:
            continue
        if origin == "*":
            raise ConfigError("SITE_ALLOWED_ORIGINS must not contain '*'")
        split = urlsplit(origin)
        # Only a bare http(s) origin is acceptable.  file:, data:, null,
        # userinfo, paths, queries and fragments would all end up echoed in
        # Access-Control-Allow-Origin, so they fail at start-up instead.
        if (
            split.scheme not in {"http", "https"}
            or not split.hostname
            or split.username
            or split.password
            or split.path
            or split.query
            or split.fragment
            or f"{split.scheme}://{split.netloc}" != origin
        ):
            raise ConfigError(
                f"origin {origin!r} must be http(s)://host[:port] with no path, query or userinfo"
            )
        if origin not in origins:
            origins.append(origin)
    if not origins:
        raise ConfigError("SITE_ALLOWED_ORIGINS must list at least one origin")
    return tuple(origins)


def parse_trusted_proxies(raw: str) -> tuple[str, ...]:
    """Validate the proxies whose X-Forwarded-For header may be believed."""

    networks: list[str] = []
    for part in raw.split(","):
        value = part.strip()
        if not value:
            continue
        try:
            network = ip_network(value, strict=False)
        except ValueError as exc:
            raise ConfigError(f"SITE_TRUSTED_PROXIES entry {value!r} is not a CIDR") from exc
        text = str(network)
        if text not in networks:
            networks.append(text)
    return tuple(networks)


@dataclass(frozen=True, slots=True)
class Settings:
    """Immutable configuration snapshot for one process."""

    org_id: UUID
    site_id: UUID
    database_url: str
    allowed_origins: tuple[str, ...]
    redis_url: str | None = None
    get_limit_per_minute: int = 120
    post_limit_per_minute: int = 10
    rate_window_seconds: int = 60
    cache_max_age_seconds: int = 300
    max_request_bytes: int = 65536
    trust_proxy_headers: bool = False
    trusted_proxies: tuple[str, ...] = ()
    rate_limit_prefix: str = "site:rl"

    @classmethod
    def from_env(cls) -> "Settings":
        redis_url = os.environ.get("SITE_REDIS_URL", "").strip() or None
        trust_proxy_headers = _bool("SITE_TRUST_PROXY_HEADERS", False)
        trusted_proxies = parse_trusted_proxies(os.environ.get("SITE_TRUSTED_PROXIES", ""))
        if trust_proxy_headers and not trusted_proxies:
            # Believing X-Forwarded-For from anyone would let a caller pick its
            # own rate limit identity, so the proxy list is mandatory.
            raise ConfigError(
                "SITE_TRUSTED_PROXIES is required when SITE_TRUST_PROXY_HEADERS is enabled"
            )
        return cls(
            org_id=UUID(_require("SITE_ORG_ID")),
            site_id=UUID(_require("SITE_SITE_ID")),
            database_url=_require("SITE_DATABASE_URL"),
            allowed_origins=parse_origin_list(_require("SITE_ALLOWED_ORIGINS")),
            redis_url=redis_url,
            get_limit_per_minute=_positive_int("SITE_RATE_GET_PER_MINUTE", 120),
            post_limit_per_minute=_positive_int("SITE_RATE_POST_PER_MINUTE", 10),
            rate_window_seconds=_positive_int("SITE_RATE_WINDOW_SECONDS", 60),
            cache_max_age_seconds=_positive_int("SITE_CACHE_MAX_AGE_SECONDS", 300),
            max_request_bytes=_positive_int("SITE_MAX_REQUEST_BYTES", 65536),
            trust_proxy_headers=trust_proxy_headers,
            trusted_proxies=trusted_proxies,
            rate_limit_prefix=os.environ.get("SITE_RATE_LIMIT_PREFIX", "site:rl").strip() or "site:rl",
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings, built once from the environment."""

    return Settings.from_env()
