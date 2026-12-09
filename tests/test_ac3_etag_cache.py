"""AC3: GET carries a strong ETag and a matching If-None-Match gives 304."""

from __future__ import annotations

CACHE_CONTROL = "public, max-age=300"


def test_get_has_cache_control_and_strong_etag(client, seed):
    seed.page("about")
    response = client.get("/api/site/pages")

    assert response.status_code == 200
    assert response.headers["cache-control"] == CACHE_CONTROL
    etag = response.headers["etag"]
    assert etag.startswith('"') and etag.endswith('"')
    assert len(etag) == 34  # 32 hex characters plus the two quotes


def test_same_if_none_match_returns_304_without_body(client, seed):
    seed.page("about")
    first = client.get("/api/site/pages")
    etag = first.headers["etag"]

    second = client.get("/api/site/pages", headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.content == b""
    assert second.headers["etag"] == etag
    assert second.headers["cache-control"] == CACHE_CONTROL


def test_weak_and_listed_validators_also_match(client, seed):
    seed.page("about")
    etag = client.get("/api/site/pages").headers["etag"]

    weak = client.get("/api/site/pages", headers={"If-None-Match": f"W/{etag}"})
    assert weak.status_code == 304

    listed = client.get(
        "/api/site/pages", headers={"If-None-Match": f'"stale-value", {etag}'}
    )
    assert listed.status_code == 304

    wildcard = client.get("/api/site/pages", headers={"If-None-Match": "*"})
    assert wildcard.status_code == 304


def test_stale_validator_gets_fresh_body_and_new_etag(client, seed):
    seed.page("about")
    old_etag = client.get("/api/site/pages").headers["etag"]

    seed.page("membership")
    fresh = client.get("/api/site/pages", headers={"If-None-Match": old_etag})

    assert fresh.status_code == 200
    assert fresh.headers["etag"] != old_etag
    assert len(fresh.json()["data"]["items"]) == 2


def test_detail_settings_and_healthz_are_cacheable(client, seed):
    seed.page("about")
    seed.setting("site_name", {"value": "Member Space"})

    for path in ("/api/site/pages/about", "/api/site/settings", "/api/site/healthz"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == CACHE_CONTROL, path
        etag = response.headers["etag"]
        conditional = client.get(path, headers={"If-None-Match": etag})
        assert conditional.status_code == 304, path
        assert conditional.content == b""


def test_post_is_not_cached(client):
    response = client.post(
        "/api/site/leads",
        json={"name": "A", "contact": "a@example.test", "message": "hello"},
    )
    assert response.status_code == 201
    assert "etag" not in response.headers
    assert "cache-control" not in response.headers


def test_error_responses_are_not_publicly_cacheable(client):
    response = client.get("/api/site/pages/missing")
    assert response.status_code == 404
    assert response.headers.get("cache-control") is None
