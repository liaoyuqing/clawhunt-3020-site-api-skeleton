"""Print measured acceptance evidence against the configured deployment.

Runs the real application (PostgreSQL + Redis from SITE_* variables) through
an in-process HTTP client, prints one line per acceptance criterion, and
cleans up its own rows and Redis keys afterwards.  Used to produce
docs/checks/ac-evidence.log; pytest covers the same behaviour in detail.
"""

from __future__ import annotations

import argparse
import dataclasses
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import delete, select, text  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app.config import Settings, get_settings  # noqa: E402
from app.db import build_session_factory  # noqa: E402
from app.main import build_limiter, create_app  # noqa: E402
from app.models import SiteLead, SitePage, SiteSetting  # noqa: E402

OTHER_ORG = uuid.UUID("00000000-0000-4000-8000-0000000000c3")
OTHER_SITE = uuid.UUID("00000000-0000-4000-8000-0000000000d4")
MARK = "ac-evidence"


def seed(factory, settings: Settings) -> None:
    now = datetime.now(timezone.utc)
    rows = [
        ("ev-about", "published", 1, False, settings.org_id),
        ("ev-membership", "published", 2, False, settings.org_id),
        ("ev-draft", "draft", 3, False, settings.org_id),
        ("ev-archived", "archived", 4, False, settings.org_id),
        ("ev-deleted", "published", 5, True, settings.org_id),
        ("ev-other-org", "published", 6, False, OTHER_ORG),
    ]
    with factory() as session:
        # The demo database is disposable: start from an empty set so the
        # measured counts do not depend on what an earlier seed script left
        # behind.
        session.execute(text("TRUNCATE TABLE site_pages, site_settings, site_leads"))
        for slug, status, order, deleted, org in rows:
            session.add(
                SitePage(
                    org_id=org,
                    site_id=settings.site_id,
                    created_by=MARK,
                    slug=slug,
                    title=slug,
                    summary=slug,
                    body=slug,
                    status=status,
                    sort_order=order,
                    deleted_at=now if deleted else None,
                )
            )
        session.add(
            SiteSetting(
                org_id=settings.org_id,
                site_id=settings.site_id,
                created_by=MARK,
                setting_key="ev-site-name",
                value_json={"text": "Member Space"},
                status="published",
            )
        )
        session.add(
            SiteSetting(
                org_id=settings.org_id,
                site_id=settings.site_id,
                created_by=MARK,
                setting_key="ev-internal",
                value_json={"text": "draft"},
                status="draft",
            )
        )
        session.commit()


def cleanup(factory, settings: Settings, prefix: str, redis_client) -> None:
    with factory() as session:
        session.execute(delete(SitePage).where(SitePage.created_by == MARK))
        session.execute(delete(SiteSetting).where(SiteSetting.created_by == MARK))
        session.execute(delete(SiteLead).where(SiteLead.created_by == "anonymous", SiteLead.message == MARK))
        session.commit()
    try:
        for key in redis_client.scan_iter(match=f"{prefix}:*"):
            redis_client.delete(key)
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="docs/checks/ac-evidence.log")
    args = parser.parse_args()

    base = get_settings()
    prefix = f"site:rl:evidence:{uuid.uuid4().hex[:8]}"
    settings = dataclasses.replace(base, rate_limit_prefix=prefix)
    factory = build_session_factory(settings.database_url)
    limiter = build_limiter(settings)
    app = create_app(settings, session_factory=factory, limiter=limiter)
    client = TestClient(
        app,
        client=("evidence-client.site.test", 50000),
        headers={"X-Site-Client": "site-web"},
        raise_server_exceptions=False,
    )
    tenant_client = TestClient(
        app,
        client=("evidence-tenant.site.test", 50001),
        headers={"X-Site-Client": "site-web"},
        raise_server_exceptions=False,
    )

    report: list[str] = []
    ok = True

    with factory() as session:
        pg_version = session.scalar(text("SELECT current_setting('server_version')"))
    report.append("order 3020 acceptance evidence (measured, not estimated)")
    report.append(f"run_at: {datetime.now(timezone.utc).isoformat(timespec='seconds')}")
    report.append(f"postgres: {pg_version}")
    report.append(f"redis_ping: {limiter.ping()}")
    report.append("")

    try:
        seed(factory, settings)

        # AC1 -- hidden rows are invisible on every public route
        pages = client.get("/api/site/pages").json()["data"]
        slugs = [item["slug"] for item in pages["items"]]
        detail_codes = [
            client.get(f"/api/site/pages/{slug}").status_code
            for slug in ("ev-draft", "ev-archived", "ev-deleted", "ev-other-org")
        ]
        settings_keys = [item["key"] for item in client.get("/api/site/settings").json()["data"]["items"]]
        with factory() as session:
            db_rows = session.scalar(text("SELECT count(*) FROM site_pages"))
        ac1 = (
            slugs == ["ev-about", "ev-membership"]
            and pages["total"] == 2
            and detail_codes == [404, 404, 404, 404]
            and settings_keys == ["ev-site-name"]
            and db_rows == 6
        )
        ok = ok and ac1
        report.append(
            f"AC1 {'PASS' if ac1 else 'FAIL'} published_returned={len(slugs)} total={pages['total']} "
            f"hidden_detail_404={detail_codes} visible_settings={settings_keys} db_rows={db_rows}"
        )

        # AC2 -- 11th POST in one window is 429 with Retry-After
        lead = {"name": "Evidence Visitor", "contact": "evidence@example.test", "message": MARK}
        first_ten = [client.post("/api/site/leads", json=lead).status_code for _ in range(10)]
        blocked = client.post("/api/site/leads", json=lead)
        retry_after = blocked.headers.get("Retry-After", "")
        ac2 = (
            first_ten == [202] * 10
            and blocked.status_code == 429
            and retry_after.isdigit()
            and 1 <= int(retry_after) <= 60
            and blocked.json()["code"] == 429
        )
        ok = ok and ac2
        report.append(
            f"AC2 {'PASS' if ac2 else 'FAIL'} first_ten={first_ten} eleventh={blocked.status_code} "
            f"retry_after={retry_after} body_code={blocked.json()['code']}"
        )

        # AC3 -- ETag and conditional 304
        first = client.get("/api/site/pages")
        etag = first.headers.get("ETag", "")
        conditional = client.get("/api/site/pages", headers={"If-None-Match": etag})
        ac3 = (
            first.status_code == 200
            and first.headers.get("Cache-Control") == "public, max-age=300"
            and len(etag) == 34
            and conditional.status_code == 304
            and conditional.content == b""
        )
        ok = ok and ac3
        report.append(
            f"AC3 {'PASS' if ac3 else 'FAIL'} etag={etag} cache_control={first.headers.get('Cache-Control')} "
            f"conditional={conditional.status_code} body_bytes={len(conditional.content)}"
        )

        # AC4 -- foreign tenant identifiers are ignored
        foreign = client.get(
            "/api/site/pages",
            params={"org_id": str(OTHER_ORG), "site_id": str(OTHER_SITE)},
        ).json()["data"]
        rejected = tenant_client.post(
            "/api/site/leads",
            json={**lead, "org_id": str(OTHER_ORG), "site_id": str(OTHER_SITE)},
            params={"org_id": str(OTHER_ORG)},
        )
        with factory() as session:
            leads_before = len(session.scalars(select(SiteLead)).all())
        created = tenant_client.post("/api/site/leads", json=lead)
        with factory() as session:
            leads_after = len(session.scalars(select(SiteLead)).all())
        ac4 = (
            [item["slug"] for item in foreign["items"]] == ["ev-about", "ev-membership"]
            and rejected.status_code == 422
            and created.status_code == 202
            and created.json()["data"]["stored"] is False
            and leads_after == leads_before
        )
        ok = ok and ac4
        report.append(
            f"AC4 {'PASS' if ac4 else 'FAIL'} foreign_query_slugs={len(foreign['items'])} "
            f"tenant_body_status={rejected.status_code} clean_post_status={created.status_code} "
            f"stored={created.json()['data']['stored']} leads_before={leads_before} "
            f"leads_after={leads_after} tenant_rows_visible={len(foreign['items'])}"
        )
    finally:
        try:
            cleanup(factory, settings, prefix, limiter._client)  # noqa: SLF001
        except Exception as exc:  # pragma: no cover - best effort cleanup
            report.append(f"cleanup_warning: {exc.__class__.__name__}")
        report.append("")
        report.append(f"overall: {'PASS' if ok else 'FAIL'}")

    out_path = (ROOT / args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(report) + "\n", encoding="utf-8")
    print("\n".join(report))
    print(f"written: {out_path.relative_to(ROOT).as_posix()}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
