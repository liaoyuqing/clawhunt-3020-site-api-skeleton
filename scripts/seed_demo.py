"""Insert a deterministic demo data set for one deployment.

Safe to re-run: rows are matched by (org_id, site_id, slug / setting_key) and
updated in place.  The data is entirely fictional.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import build_session_factory  # noqa: E402
from app.models import SitePage, SiteSetting  # noqa: E402

PAGES = [
    {
        "slug": "about",
        "title": "About the member space",
        "summary": "Who we are and how the space is organised.",
        "body": "A fictional member space shared by about one hundred member companies.",
        "status": "published",
        "sort_order": 10,
        "published": True,
    },
    {
        "slug": "membership",
        "title": "Membership",
        "summary": "What a membership includes.",
        "body": "Meeting rooms, events and an introduction service for member companies.",
        "status": "published",
        "sort_order": 20,
        "published": True,
    },
    {
        "slug": "draft-preview",
        "title": "Draft preview",
        "summary": "Never visible on the public site.",
        "body": "Draft body used to prove that drafts stay hidden.",
        "status": "draft",
        "sort_order": 30,
        "published": False,
    },
    {
        "slug": "archived-notice",
        "title": "Archived notice",
        "summary": "Archived pages are not public either.",
        "body": "Archived body used to prove that archived rows stay hidden.",
        "status": "archived",
        "sort_order": 40,
        "published": False,
    },
    {
        "slug": "legacy-notice",
        "title": "Legacy notice",
        "summary": "Soft deleted.",
        "body": "Soft deleted body used to prove that deleted rows stay hidden.",
        "status": "published",
        "sort_order": 50,
        "published": True,
        "deleted": True,
    },
]

SETTINGS = [
    {"key": "site_name", "value": {"text": "Member Space"}, "status": "published"},
    {"key": "join_cta", "value": {"label": "Request a visit", "path": "/join"}, "status": "published"},
    {"key": "internal_note", "value": {"text": "draft only"}, "status": "draft"},
]


def _upsert_page(session, settings, spec):
    row = session.scalars(
        select(SitePage).where(
            SitePage.org_id == settings.org_id,
            SitePage.site_id == settings.site_id,
            SitePage.slug == spec["slug"],
        )
    ).first()
    if row is None:
        row = SitePage(org_id=settings.org_id, site_id=settings.site_id, created_by="seed")
        session.add(row)
    row.slug = spec["slug"]
    row.title = spec["title"]
    row.summary = spec["summary"]
    row.body = spec["body"]
    row.status = spec["status"]
    row.sort_order = spec["sort_order"]
    row.published_at = datetime.now(timezone.utc) if spec.get("published") else None
    row.deleted_at = datetime.now(timezone.utc) if spec.get("deleted") else None
    return row


def _upsert_setting(session, settings, spec):
    row = session.scalars(
        select(SiteSetting).where(
            SiteSetting.org_id == settings.org_id,
            SiteSetting.site_id == settings.site_id,
            SiteSetting.setting_key == spec["key"],
        )
    ).first()
    if row is None:
        row = SiteSetting(org_id=settings.org_id, site_id=settings.site_id, created_by="seed")
        session.add(row)
    row.setting_key = spec["key"]
    row.value_json = spec["value"]
    row.status = spec["status"]
    row.deleted_at = None
    return row


def main() -> int:
    settings = get_settings()
    factory = build_session_factory(settings.database_url)
    with factory() as session:
        for spec in PAGES:
            _upsert_page(session, settings, spec)
        for spec in SETTINGS:
            _upsert_setting(session, settings, spec)
        session.commit()

    published = sum(1 for item in PAGES if item["status"] == "published" and not item.get("deleted"))
    print(f"seeded org={settings.org_id} site={settings.site_id}")
    print(f"pages total={len(PAGES)} published={published} hidden={len(PAGES) - published}")
    print(f"settings total={len(SETTINGS)} published={sum(1 for item in SETTINGS if item['status'] == 'published')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
