"""AC4: tenant identity comes from the environment, never from the request."""

from __future__ import annotations

from sqlalchemy import select

from app.models import SiteLead, SiteSetting
from tests.conftest import ORG_ID, OTHER_ORG_ID, OTHER_SITE_ID, SITE_ID

LEAD = {
    "name": "Test Visitor",
    "contact": "visitor@example.test",
    "message": "Please send the membership handbook.",
}


def test_other_org_query_parameter_is_ignored(client, seed):
    seed.page("own-page")
    seed.page("other-org-page", org_id=OTHER_ORG_ID)
    seed.page("other-site-page", site_id=OTHER_SITE_ID)

    response = client.get(
        "/api/site/pages",
        params={"org_id": str(OTHER_ORG_ID), "site_id": str(OTHER_SITE_ID)},
    )

    assert response.status_code == 200
    payload = response.json()["data"]
    assert [item["slug"] for item in payload["items"]] == ["own-page"]
    assert payload["total"] == 1


def test_cannot_read_another_org_page_by_slug(client, seed):
    seed.page("other-org-page", org_id=OTHER_ORG_ID)
    assert client.get("/api/site/pages/other-org-page").status_code == 404


def test_settings_stay_in_env_scope(client, seed, session_factory):
    seed.setting("own_setting", {"value": 1})
    seed.setting("other_setting", {"value": 2}, org_id=OTHER_ORG_ID)

    response = client.get(
        "/api/site/settings",
        params={"org_id": str(OTHER_ORG_ID), "site_id": str(OTHER_SITE_ID)},
    )
    keys = [item["key"] for item in response.json()["data"]["items"]]
    assert keys == ["own_setting"]

    with session_factory() as session:
        own = session.scalars(
            select(SiteSetting).where(SiteSetting.setting_key == "own_setting")
        ).one()
    assert own.org_id == ORG_ID
    assert own.site_id == SITE_ID


def test_post_body_tenant_fields_are_rejected(client, session_factory):
    payload = {
        **LEAD,
        "org_id": str(OTHER_ORG_ID),
        "site_id": str(OTHER_SITE_ID),
    }
    response = client.post(
        "/api/site/leads",
        params={"org_id": str(OTHER_ORG_ID), "site_id": str(OTHER_SITE_ID)},
        json=payload,
    )
    assert response.status_code == 422, response.text
    fields = {tuple(error["loc"]) for error in response.json()["data"]["errors"]}
    assert ("body", "org_id") in fields
    assert ("body", "site_id") in fields

    with session_factory() as session:
        assert session.scalars(select(SiteLead)).all() == []

    accepted = client.post(
        "/api/site/leads",
        params={"org_id": str(OTHER_ORG_ID), "site_id": str(OTHER_SITE_ID)},
        json=LEAD,
    )
    assert accepted.status_code == 202, accepted.text
    body = accepted.json()["data"]
    assert body["accepted"] is True
    assert body["stored"] is False
    with session_factory() as session:
        assert session.scalars(select(SiteLead)).all() == []

    # The write path never persists, so tenant columns cannot be smuggled in
    # through it either: the env scope is the only scope this service has.
    with session_factory() as session:
        assert session.scalars(select(SiteLead).where(SiteLead.org_id == ORG_ID)).all() == []


def test_healthz_reports_configured_scope(client):
    body = client.get("/api/site/healthz").json()["data"]
    assert body["site"]["org_id"] == str(ORG_ID)
    assert body["site"]["site_id"] == str(SITE_ID)
