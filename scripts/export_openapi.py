"""Export the /api/site part of the OpenAPI document to docs/openapi-site.json."""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.core.ratelimit import FixedWindowLimiter  # noqa: E402
from app.main import create_app  # noqa: E402

OUT = ROOT / "docs" / "openapi-site.json"


def main() -> int:
    settings = Settings(
        org_id=uuid.UUID("00000000-0000-4000-8000-0000000000a1"),
        site_id=uuid.UUID("00000000-0000-4000-8000-0000000000b2"),
        database_url="postgresql+psycopg://unused",
        allowed_origins=("https://www.example.test",),
        rate_limit_prefix="site:rl:export",
    )
    app = create_app(
        settings,
        session_factory=lambda: None,
        limiter=FixedWindowLimiter(None, prefix="site:rl:export"),
    )
    document = app.openapi()
    document["paths"] = {
        path: item
        for path, item in document["paths"].items()
        if path.startswith("/api/site/") and path not in {"/api/site/openapi.json", "/api/site/docs"}
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} paths={len(document['paths'])} bytes={OUT.stat().st_size}")
    for path in sorted(document["paths"]):
        methods = ",".join(sorted(method.upper() for method in document["paths"][path]))
        print(f"  {path} [{methods}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
