"""Request size and payload validation guards for the anonymous POST route."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_oversized_body_is_rejected_before_parsing(app):
    payload = {"name": "x" * 70000, "contact": "anon@example.test", "message": "hi"}
    with TestClient(app, client=("anon-a.site.test", 51000)) as client:
        response = client.post("/api/site/leads", json=payload)
    assert response.status_code == 413
    body = response.json()
    assert body["code"] == 413
    assert body["data"]["max_bytes"] == 65536


def test_field_constraints_return_422_not_500(client):
    response = client.post(
        "/api/site/leads",
        json={"name": "", "contact": "x", "message": "m" * 1001},
    )
    assert response.status_code == 422
    assert response.json()["code"] == 422
    errors = response.json()["data"]["errors"]
    assert {tuple(error["loc"]) for error in errors} == {
        ("body", "name"),
        ("body", "contact"),
        ("body", "message"),
    }
