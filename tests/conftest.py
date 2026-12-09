"""Test fixtures: real PostgreSQL 16 schema, Redis or fakeredis.

Set SITE_TEST_DATABASE_URL to a PostgreSQL 16 database.  The suite creates an
isolated schema, runs the real Alembic migration into it, and drops it again.
Set SITE_TEST_REDIS_URL to run the limiter against a real Redis; otherwise an
in-process fakeredis stands in.  No credential is ever read from the repo.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from starlette.testclient import TestClient

from app.config import Settings
from app.core.ratelimit import FixedWindowLimiter
from app.db import build_engine, build_session_factory
from app.main import create_app
from app.models import SitePage, SiteSetting

ROOT = Path(__file__).resolve().parents[1]
# A random suffix keeps concurrent runs (several agents share one database)
# from dropping each other's schema.  Pin SITE_TEST_SCHEMA to reproduce a run.
SCHEMA = os.environ.get("SITE_TEST_SCHEMA") or f"clawhunt_3020_test_{uuid.uuid4().hex[:8]}"
DATABASE_URL = os.environ.get("SITE_TEST_DATABASE_URL", "").strip()
REDIS_URL = os.environ.get("SITE_TEST_REDIS_URL", "").strip()

ALLOWED_ORIGIN = "https://www.member-site.test"
DISALLOWED_ORIGIN = "https://not-allowed.example"

ORG_ID = uuid.UUID("00000000-0000-4000-8000-0000000000a1")
SITE_ID = uuid.UUID("00000000-0000-4000-8000-0000000000b2")
OTHER_ORG_ID = uuid.UUID("00000000-0000-4000-8000-0000000000c3")
OTHER_SITE_ID = uuid.UUID("00000000-0000-4000-8000-0000000000d4")


class FrozenClock:
    """Deterministic clock so a suite run cannot straddle a window boundary."""

    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

if not DATABASE_URL:
    raise RuntimeError(
        "SITE_TEST_DATABASE_URL is required, for example "
        "postgresql+psycopg://user:password@db-host:5432/member_site_test"
    )


def _with_schema(url: str, schema: str) -> str:
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}options=-csearch_path%3D{schema}"


@pytest.fixture(scope="session")
def admin_engine():
    engine = build_engine(DATABASE_URL)
    with engine.begin() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
        conn.execute(text(f'CREATE SCHEMA "{SCHEMA}"'))
    yield engine
    with engine.begin() as conn:
        conn.execute(text(f'DROP SCHEMA IF EXISTS "{SCHEMA}" CASCADE'))
    engine.dispose()


@pytest.fixture(scope="session")
def database_url(admin_engine) -> str:
    url = _with_schema(DATABASE_URL, SCHEMA)
    previous = os.environ.get("SITE_DATABASE_URL")
    os.environ["SITE_DATABASE_URL"] = url
    try:
        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "alembic"))
        command.upgrade(config, "head")
    finally:
        if previous is None:
            os.environ.pop("SITE_DATABASE_URL", None)
        else:
            os.environ["SITE_DATABASE_URL"] = previous
    return url


@pytest.fixture(scope="session")
def engine(database_url):
    engine = build_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def session_factory(engine):
    from sqlalchemy.orm import Session, sessionmaker

    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


@pytest.fixture(autouse=True)
def clean_tables(engine):
    with engine.begin() as conn:
        conn.execute(text("TRUNCATE TABLE site_pages, site_settings, site_leads"))
    yield


@pytest.fixture
def redis_client():
    if REDIS_URL:
        import redis
        import time
        from redis.exceptions import ConnectionError as RedisConnectionError
        from redis.exceptions import TimeoutError as RedisTimeoutError

        client = redis.Redis.from_url(
            REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=5.0,
            socket_timeout=5.0,
        )
        # A shared remote Redis occasionally drops a TCP handshake; retry the
        # health check instead of turning infrastructure jitter into a test
        # failure.
        for attempt in range(3):
            try:
                client.ping()
                break
            except (RedisConnectionError, RedisTimeoutError):
                if attempt == 2:
                    raise
                time.sleep(2)
    else:
        import fakeredis

        client = fakeredis.FakeRedis(decode_responses=True)
    yield client
    client.close()


@pytest.fixture
def rate_limit_prefix() -> str:
    # Unique per test: keys can never leak between tests or between runs.
    return f"site:rl:test:{uuid.uuid4().hex[:12]}"


@pytest.fixture
def settings(rate_limit_prefix) -> Settings:
    return Settings(
        org_id=ORG_ID,
        site_id=SITE_ID,
        database_url="postgresql+psycopg://unused",
        allowed_origins=(ALLOWED_ORIGIN,),
        redis_url=None,
        rate_limit_prefix=rate_limit_prefix,
    )


@pytest.fixture
def limiter(redis_client, rate_limit_prefix) -> FixedWindowLimiter:
    return FixedWindowLimiter(
        redis_client, prefix=rate_limit_prefix, window_seconds=60, clock=FrozenClock()
    )


@pytest.fixture
def app(settings, session_factory, limiter):
    return create_app(settings, session_factory=session_factory, limiter=limiter)


@pytest.fixture
def client(app) -> TestClient:
    # The write endpoint requires a custom header (CSRF defence); the fixture
    # models a genuine first-party page that always sends it.
    with TestClient(
        app,
        client=("anon-a.site.test", 51000),
        headers={"X-Site-Client": "site-web"},
        raise_server_exceptions=False,
    ) as test_client:
        yield test_client


@dataclass
class Seed:
    session_factory: object

    def page(
        self,
        slug: str,
        *,
        status: str = "published",
        deleted: bool = False,
        org_id: uuid.UUID = ORG_ID,
        site_id: uuid.UUID = SITE_ID,
        title: str | None = None,
        sort_order: int = 0,
        body: str = "demo body",
    ) -> SitePage:
        with self.session_factory() as session:
            page = SitePage(
                org_id=org_id,
                site_id=site_id,
                created_by="seed",
                slug=slug,
                title=title or slug.replace("-", " ").title(),
                summary=f"summary of {slug}",
                body=body,
                status=status,
                sort_order=sort_order,
            )
            if deleted:
                from datetime import datetime, timezone

                page.deleted_at = datetime.now(timezone.utc)
            session.add(page)
            session.commit()
            session.refresh(page)
            return page

    def setting(
        self,
        key: str,
        value: dict | None = None,
        *,
        status: str = "published",
        deleted: bool = False,
        org_id: uuid.UUID = ORG_ID,
        site_id: uuid.UUID = SITE_ID,
    ) -> SiteSetting:
        with self.session_factory() as session:
            row = SiteSetting(
                org_id=org_id,
                site_id=site_id,
                created_by="seed",
                setting_key=key,
                value_json=value or {"enabled": True},
                status=status,
            )
            if deleted:
                from datetime import datetime, timezone

                row.deleted_at = datetime.now(timezone.utc)
            session.add(row)
            session.commit()
            session.refresh(row)
            return row


@pytest.fixture
def seed(session_factory) -> Seed:
    return Seed(session_factory)
