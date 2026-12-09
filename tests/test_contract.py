"""Contract checks: envelope, CORS, parameter bounds, OpenAPI surface."""

from __future__ import annotations

import pytest

from app.config import ConfigError, Settings, parse_origin_list, parse_trusted_proxies
from app.main import create_app
from starlette.testclient import TestClient

from tests.conftest import ALLOWED_ORIGIN, DISALLOWED_ORIGIN


def test_success_envelope_shape(client):
    body = client.get("/api/site/pages").json()
    assert set(body) == {"code", "message", "data"}
    assert body["code"] == 0
    assert body["message"] == "ok"


def test_not_found_and_method_errors_use_envelope(client):
    missing = client.get("/api/site/unknown")
    assert missing.status_code == 404
    assert missing.json()["code"] == 404

    wrong_method = client.put("/api/site/pages")
    assert wrong_method.status_code == 405
    assert wrong_method.json()["code"] == 405


def test_validation_error_uses_envelope(client):
    response = client.post("/api/site/leads", json={"name": "", "contact": "x"})
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == 422
    assert body["message"] == "validation failed"
    assert body["data"]["errors"]


def test_cors_allows_listed_origin(client):
    response = client.get("/api/site/pages", headers={"Origin": ALLOWED_ORIGIN})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN


def test_cors_omits_unlisted_origin(client):
    response = client.get("/api/site/pages", headers={"Origin": DISALLOWED_ORIGIN})
    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


def test_cors_preflight(client):
    response = client.options(
        "/api/site/pages",
        headers={
            "Origin": ALLOWED_ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "If-None-Match",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert "GET" in response.headers["access-control-allow-methods"]


def test_cors_preflight_from_unlisted_origin_is_rejected(client):
    response = client.options(
        "/api/site/pages",
        headers={"Origin": DISALLOWED_ORIGIN, "Access-Control-Request-Method": "GET"},
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_pagination_bounds(client):
    assert client.get("/api/site/pages", params={"limit": 50}).status_code == 200
    assert client.get("/api/site/pages", params={"limit": 51}).status_code == 422
    assert client.get("/api/site/pages", params={"limit": 0}).status_code == 422
    assert client.get("/api/site/pages", params={"offset": -1}).status_code == 422


def test_healthz(client):
    response = client.get("/api/site/healthz")
    assert response.status_code == 200
    body = response.json()["data"]
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["service"] == "site-api"


def test_openapi_documents_public_paths_without_tenant_parameters(client):
    spec = client.get("/api/site/openapi.json").json()
    paths = spec["paths"]
    for path in ("/api/site/pages", "/api/site/pages/{slug}", "/api/site/settings", "/api/site/leads", "/api/site/healthz"):
        assert path in paths
    parameters = [item["name"] for item in paths["/api/site/pages"]["get"]["parameters"]]
    assert "org_id" not in parameters
    assert "site_id" not in parameters


def test_origin_list_rejects_wildcard():
    with pytest.raises(ConfigError):
        parse_origin_list("https://www.example.test,*")
    with pytest.raises(ConfigError):
        parse_origin_list("  ,  ")
    for unsafe in (
        "null",
        "file:///etc/passwd",
        "data:text/html,<script>alert(1)</script>",
        "https://www.example.test/app",
        "https://user:pass@www.example.test",
    ):
        with pytest.raises(ConfigError):
            parse_origin_list(unsafe)
    assert parse_origin_list("https://a.example.test/,https://b.example.test") == (
        "https://a.example.test",
        "https://b.example.test",
    )


def test_non_http_origins_never_receive_cors_headers(client):
    for origin in ("null", "file:///etc/passwd", "data:text/html,x"):
        response = client.get("/api/site/pages", headers={"Origin": origin})
        assert response.status_code == 200
        assert "access-control-allow-origin" not in response.headers


def test_wildcard_origin_cannot_start_the_app(settings, session_factory):
    import dataclasses

    broken = dataclasses.replace(settings, allowed_origins=("*",))
    with pytest.raises(ConfigError):
        create_app(broken, session_factory=session_factory)


def test_trust_proxy_headers_require_an_explicit_proxy_list(monkeypatch):
    monkeypatch.setenv("SITE_ORG_ID", "00000000-0000-4000-8000-0000000000a1")
    monkeypatch.setenv("SITE_SITE_ID", "00000000-0000-4000-8000-0000000000b2")
    monkeypatch.setenv("SITE_DATABASE_URL", "postgresql+psycopg://unused")
    monkeypatch.setenv("SITE_ALLOWED_ORIGINS", "https://www.member-site.test")
    monkeypatch.setenv("SITE_TRUST_PROXY_HEADERS", "1")
    monkeypatch.delenv("SITE_TRUSTED_PROXIES", raising=False)
    with pytest.raises(ConfigError):
        Settings.from_env()

    monkeypatch.setenv("SITE_TRUSTED_PROXIES", "10.0.0.0/8, 192.168.1.0/24")
    assert parse_trusted_proxies("10.0.0.0/8, 192.168.1.0/24") == (
        "10.0.0.0/8",
        "192.168.1.0/24",
    )
    with pytest.raises(ConfigError):
        parse_trusted_proxies("not-a-network")


def test_second_client_ip_is_not_affected_by_first(app):
    with TestClient(app, client=("anon-a.site.test", 51000)) as first:
        for _ in range(10):
            assert first.post(
                "/api/site/leads",
                headers={"X-Site-Client": "site-web"},
                json={"name": "A", "contact": "a@example.test", "message": "hi"},
            ).status_code == 202
    with TestClient(app, client=("anon-b.site.test", 51000)) as second:
        assert second.get("/api/site/healthz").status_code == 200


def test_valid_posts_persist_nothing(client, session_factory):
    from sqlalchemy import func, select

    from app.models import SiteLead

    payload = {"name": "A", "contact": "a@example.test", "message": "hello"}
    for _ in range(3):
        response = client.post("/api/site/leads", json=payload)
        assert response.status_code == 202, response.text
        assert response.json()["data"] == {"accepted": True, "stored": False, "source": "site"}
        assert response.headers.get("etag") is None
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(SiteLead)) == 0


def test_lead_post_without_client_header_is_rejected(client, session_factory):
    from sqlalchemy import select

    from app.models import SiteLead

    bare = TestClient(
        client.app,
        client=("anon-c.site.test", 51000),
        raise_server_exceptions=False,
    )
    response = bare.post(
        "/api/site/leads",
        json={"name": "A", "contact": "a@example.test", "message": "hi"},
    )
    assert response.status_code == 422, response.text
    assert ("header", "X-Site-Client") in {
        tuple(error["loc"]) for error in response.json()["data"]["errors"]
    }
    with session_factory() as session:
        assert session.scalars(select(SiteLead)).all() == []
