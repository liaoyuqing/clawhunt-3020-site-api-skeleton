"""AC1: drafts and soft-deleted rows are invisible on every /api/site route."""

from __future__ import annotations

from tests.conftest import OTHER_ORG_ID, OTHER_SITE_ID


def test_page_list_only_returns_published_rows_of_this_site(client, seed):
    seed.page("about", sort_order=1)
    seed.page("membership", sort_order=2)
    seed.page("draft-preview", status="draft")
    seed.page("archived-notice", status="archived")
    seed.page("deleted-page", status="published", deleted=True)
    seed.page("other-tenant", org_id=OTHER_ORG_ID)
    seed.page("other-site", site_id=OTHER_SITE_ID)

    response = client.get("/api/site/pages")
    assert response.status_code == 200
    payload = response.json()
    slugs = [item["slug"] for item in payload["data"]["items"]]

    assert slugs == ["about", "membership"]
    assert payload["data"]["total"] == 2
    assert payload["code"] == 0
    # Nothing hidden may leak through the serialized body either.
    for hidden in ("draft-preview", "archived-notice", "deleted-page", "other-tenant", "other-site"):
        assert hidden not in response.text


def test_page_detail_returns_404_for_every_hidden_state(client, seed):
    seed.page("about")
    seed.page("draft-preview", status="draft")
    seed.page("archived-notice", status="archived")
    seed.page("deleted-page", deleted=True)
    seed.page("other-tenant", org_id=OTHER_ORG_ID)

    assert client.get("/api/site/pages/about").status_code == 200
    for slug in ("draft-preview", "archived-notice", "deleted-page", "other-tenant", "never-existed"):
        response = client.get(f"/api/site/pages/{slug}")
        assert response.status_code == 404, slug
        body = response.json()
        assert body["code"] == 404
        assert body["message"] == "page not found"


def test_settings_hide_draft_deleted_and_other_tenant(client, seed):
    seed.setting("site_name", {"value": "Member Space"})
    seed.setting("contact_email", {"value": "hello@example.com"})
    seed.setting("draft_setting", status="draft")
    seed.setting("deleted_setting", deleted=True)
    seed.setting("other_tenant_setting", org_id=OTHER_ORG_ID)

    response = client.get("/api/site/settings")
    assert response.status_code == 200
    keys = [item["key"] for item in response.json()["data"]["items"]]

    assert keys == ["contact_email", "site_name"]
    for hidden in ("draft_setting", "deleted_setting", "other_tenant_setting"):
        assert hidden not in response.text


def test_soft_deleted_row_still_exists_in_database(client, seed, session_factory):
    from sqlalchemy import func, select

    from app.models import SitePage

    page = seed.page("deleted-but-present", deleted=True)
    with session_factory() as session:
        total = session.scalar(select(func.count()).select_from(SitePage))
    assert total == 1
    assert page.deleted_at is not None
    assert client.get("/api/site/pages").json()["data"]["items"] == []


def test_client_cannot_ask_for_hidden_states(client, seed):
    seed.page("about")
    seed.page("draft-preview", status="draft")

    for query in (
        {"status": "draft"},
        {"deleted": "1"},
        {"include_unpublished": "true"},
        {"limit": "50", "status": "draft"},
    ):
        payload = client.get("/api/site/pages", params=query).json()
        assert [item["slug"] for item in payload["data"]["items"]] == ["about"]
