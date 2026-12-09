"""Live HTTP smoke test against a running instance (uvicorn or any host)."""

from __future__ import annotations

import argparse
import sys

import httpx


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--origin", default="https://www.member-site.test")
    parser.add_argument("--foreign-org", default="00000000-0000-4000-8000-0000000000c3")
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    lines: list[str] = []
    ok = True

    with httpx.Client(
        base_url=base, timeout=15.0, headers={"X-Site-Client": "site-web"}
    ) as client:
        health = client.get("/api/site/healthz")
        health_body = health.json()
        lines.append(
            f"GET /api/site/healthz -> {health.status_code} "
            f"status={health_body['data']['status']} database={health_body['data']['database']}"
        )
        ok = ok and health.status_code == 200

        pages = client.get("/api/site/pages")
        body = pages.json()["data"]
        etag = pages.headers.get("etag", "")
        lines.append(
            f"GET /api/site/pages -> {pages.status_code} cache-control={pages.headers.get('cache-control')} "
            f"etag={etag} items={len(body['items'])} total={body['total']}"
        )
        ok = ok and pages.status_code == 200 and etag.startswith('"')

        conditional = client.get("/api/site/pages", headers={"If-None-Match": etag})
        lines.append(
            f"GET /api/site/pages (If-None-Match) -> {conditional.status_code} "
            f"body_bytes={len(conditional.content)} etag_same={conditional.headers.get('etag') == etag}"
        )
        ok = ok and conditional.status_code == 304 and conditional.content == b""

        allowed = client.get("/api/site/pages", headers={"Origin": args.origin})
        lines.append(
            f"CORS allowed origin -> allow-origin={allowed.headers.get('access-control-allow-origin')}"
        )
        ok = ok and allowed.headers.get("access-control-allow-origin") == args.origin

        blocked = client.get("/api/site/pages", headers={"Origin": "https://not-allowed.example"})
        lines.append(
            "CORS unlisted origin -> allow-origin="
            f"{blocked.headers.get('access-control-allow-origin', '<absent>')}"
        )
        ok = ok and "access-control-allow-origin" not in blocked.headers

        foreign = client.get(
            "/api/site/pages", params={"org_id": args.foreign_org, "site_id": args.foreign_org}
        ).json()["data"]
        lines.append(f"GET /api/site/pages?org_id=<foreign> -> total={foreign['total']} slugs={[i['slug'] for i in foreign['items']]}")
        ok = ok and all(item["slug"] not in {"legacy-notice", "draft-preview"} for item in foreign["items"])

        lead = {"name": "Smoke Visitor", "contact": "smoke@example.test", "message": "smoke run"}
        codes = [client.post("/api/site/leads", json=lead).status_code for _ in range(10)]
        eleventh = client.post("/api/site/leads", json=lead)
        lines.append(
            f"POST /api/site/leads x10 -> {codes} ; 11th -> {eleventh.status_code} "
            f"retry-after={eleventh.headers.get('retry-after')} body_code={eleventh.json()['code']}"
        )
        ok = ok and codes == [201] * 10 and eleventh.status_code == 429

    print("\n".join(lines))
    print(f"overall: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
