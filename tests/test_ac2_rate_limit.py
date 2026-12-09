"""AC2: the 11th POST from one client in a window is 429 with Retry-After."""

from __future__ import annotations

import dataclasses

from starlette.testclient import TestClient

from app.core.ratelimit import FixedWindowLimiter
from app.main import create_app

LEAD = {
    "name": "Test Visitor",
    "contact": "visitor@example.test",
    "message": "Please send the membership handbook.",
}


class FakeClock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_eleventh_post_is_blocked_with_retry_after(client):
    for index in range(10):
        response = client.post("/api/site/leads", json=LEAD)
        assert response.status_code == 202, (index, response.text)

    blocked = client.post("/api/site/leads", json=LEAD)
    assert blocked.status_code == 429
    retry_after = blocked.headers["Retry-After"]
    assert retry_after.isdigit()
    assert 1 <= int(retry_after) <= 60

    body = blocked.json()
    assert body["code"] == 429
    assert body["message"] == "rate limit exceeded"
    assert body["data"]["limit"] == 10
    assert body["data"]["window_seconds"] == 60
    assert blocked.headers["X-RateLimit-Remaining"] == "0"


def test_get_budget_is_independent_from_post(client):
    for _ in range(10):
        client.post("/api/site/leads", json=LEAD)
    assert client.get("/api/site/pages").status_code == 200
    assert client.post("/api/site/leads", json=LEAD).status_code == 429


def test_get_limit_is_120_per_minute(settings, session_factory, redis_client, rate_limit_prefix):
    clock = FakeClock()
    limiter = FixedWindowLimiter(
        redis_client, prefix=rate_limit_prefix, window_seconds=60, clock=clock
    )
    app = create_app(settings, session_factory=session_factory, limiter=limiter)
    with TestClient(
        app,
        client=("anon-a.site.test", 51000),
        headers={"X-Site-Client": "site-web"},
    ) as client:
        for _ in range(120):
            assert client.get("/api/site/pages").status_code == 200
        blocked = client.get("/api/site/pages")
        assert blocked.status_code == 429
        assert blocked.headers["Retry-After"].isdigit()


def test_other_client_has_its_own_budget(app):
    with TestClient(
        app,
        client=("anon-a.site.test", 51000),
        headers={"X-Site-Client": "site-web"},
    ) as first:
        for _ in range(10):
            assert first.post("/api/site/leads", json=LEAD).status_code == 202
        assert first.post("/api/site/leads", json=LEAD).status_code == 429

    with TestClient(
        app,
        client=("anon-b.site.test", 51000),
        headers={"X-Site-Client": "site-web"},
    ) as second:
        assert second.post("/api/site/leads", json=LEAD).status_code == 202


def test_window_reset_allows_traffic_again(settings, session_factory, redis_client, rate_limit_prefix):
    clock = FakeClock()
    limiter = FixedWindowLimiter(
        redis_client, prefix=rate_limit_prefix, window_seconds=60, clock=clock
    )
    app = create_app(settings, session_factory=session_factory, limiter=limiter)
    with TestClient(
        app,
        client=("anon-a.site.test", 51000),
        headers={"X-Site-Client": "site-web"},
    ) as client:
        for _ in range(10):
            assert client.post("/api/site/leads", json=LEAD).status_code == 202
        assert client.post("/api/site/leads", json=LEAD).status_code == 429

        clock.now += 61
        assert client.post("/api/site/leads", json=LEAD).status_code == 202


def test_redis_outage_falls_back_to_local_counter(settings, session_factory):
    class BrokenRedis:
        def incr(self, key):
            raise ConnectionError("redis down")

        def expire(self, key, seconds):
            raise ConnectionError("redis down")

        def ttl(self, key):
            raise ConnectionError("redis down")

        def ping(self):
            raise ConnectionError("redis down")

        def close(self):
            pass

    limiter = FixedWindowLimiter(
        BrokenRedis(), prefix="site:rl:broken", window_seconds=60, clock=FakeClock()
    )
    app = create_app(settings, session_factory=session_factory, limiter=limiter)
    with TestClient(
        app,
        client=("anon-a.site.test", 51000),
        headers={"X-Site-Client": "site-web"},
    ) as client:
        for _ in range(10):
            response = client.post("/api/site/leads", json=LEAD)
            assert response.status_code == 202
            assert response.headers["X-RateLimit-Degraded"] == "1"
        blocked = client.post("/api/site/leads", json=LEAD)
        assert blocked.status_code == 429
        assert blocked.headers["X-RateLimit-Degraded"] == "1"
        assert 1 <= int(blocked.headers["Retry-After"]) <= 60


def test_forwarded_for_ignored_from_untrusted_peer(
    settings, session_factory, redis_client, rate_limit_prefix
):
    proxied = dataclasses.replace(
        settings,
        trust_proxy_headers=True,
        trusted_proxies=("10.44.0.0/16",),
    )
    limiter = FixedWindowLimiter(
        redis_client, prefix=rate_limit_prefix, window_seconds=60, clock=FakeClock()
    )
    app = create_app(proxied, session_factory=session_factory, limiter=limiter)
    headers = {"X-Forwarded-For": "203.0.113.7"}
    with TestClient(
        app,
        client=("anon-a.site.test", 51000),
        headers={"X-Site-Client": "site-web"},
    ) as client:
        for _ in range(10):
            assert client.post("/api/site/leads", json=LEAD, headers=headers).status_code == 202
        blocked = client.post(
            "/api/site/leads", json=LEAD, headers={"X-Forwarded-For": "203.0.113.8"}
        )
        assert blocked.status_code == 429


def test_forwarded_for_used_behind_trusted_proxy(
    settings, session_factory, redis_client, rate_limit_prefix
):
    proxied = dataclasses.replace(
        settings,
        trust_proxy_headers=True,
        trusted_proxies=("127.0.0.1/32",),
    )
    limiter = FixedWindowLimiter(
        redis_client, prefix=rate_limit_prefix, window_seconds=60, clock=FakeClock()
    )
    app = create_app(proxied, session_factory=session_factory, limiter=limiter)
    first = {"X-Forwarded-For": "203.0.113.7", "X-Site-Client": "site-web"}
    with TestClient(app, client=("127.0.0.1", 51000)) as client:
        for _ in range(10):
            assert client.post("/api/site/leads", json=LEAD, headers=first).status_code == 202
        assert client.post("/api/site/leads", json=LEAD, headers=first).status_code == 429
        other = {"X-Forwarded-For": "203.0.113.8", "X-Site-Client": "site-web"}
        assert client.post("/api/site/leads", json=LEAD, headers=other).status_code == 202


def test_post_limit_applies_to_every_path_under_the_prefix(
    settings, session_factory, redis_client, rate_limit_prefix
):
    clock = FakeClock()
    limiter = FixedWindowLimiter(
        redis_client, prefix=rate_limit_prefix, window_seconds=60, clock=clock
    )
    app = create_app(settings, session_factory=session_factory, limiter=limiter)
    with TestClient(
        app,
        client=("anon-a.site.test", 51000),
        headers={"X-Site-Client": "site-web"},
    ) as client:
        # The limiter is a middleware keyed on method + prefix, not on a route,
        # so even a path that does not exist consumes the POST budget.
        for _ in range(10):
            assert client.post("/api/site/does-not-exist", json=LEAD).status_code == 404
        blocked = client.post("/api/site/does-not-exist", json=LEAD)
        assert blocked.status_code == 429
        assert 1 <= int(blocked.headers["Retry-After"]) <= 60
