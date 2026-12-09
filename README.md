# Member site — public read API (FastAPI skeleton)

A small, self-contained backend that serves the anonymous read traffic of a
public member-space website. Every endpoint under `/api/site` returns published
content only, carries a cache validator, and is protected by a per-client-IP
rate limit. All sample content in this repository is fictional.

## Stack

| Layer | Choice |
| --- | --- |
| Runtime | Python 3.11+ |
| HTTP | FastAPI 0.165 / Starlette |
| ORM | SQLAlchemy 2.1 (typed, 2.0 style) |
| Migrations | Alembic 1.20 |
| Database | PostgreSQL 16 (pgvector 0.8 available but unused here) |
| Counter store | Redis 7 |
| Tests | pytest 8 + httpx TestClient |

## Layout

```
app/
  main.py                application factory, middleware order, error envelope
  config.py              environment parsing, fail-fast validation
  db.py                  engine / session factory
  models.py              business tables with the shared audit columns
  schemas.py             request and response models
  api/site.py            /api/site routes
  api/deps.py            request-scoped session
  core/public_scope.py   the single published + soft-delete filter
  core/envelope.py       {code, message, data} helpers
  core/cache.py          strong ETag + 304 handling
  core/ratelimit.py      fixed-window limiter and middleware
alembic/                 migration scripts
scripts/                 seed data, OpenAPI export, evidence helpers
tests/                   acceptance and contract tests
docs/openapi-site.json   exported OpenAPI fragment for the public routes
```

## Configuration

Everything is read from the environment; nothing is stored in the repository.

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `SITE_ORG_ID` | yes | — | UUID of the organisation this deployment serves |
| `SITE_SITE_ID` | yes | — | UUID of the site inside that organisation |
| `SITE_DATABASE_URL` | yes | — | SQLAlchemy URL, e.g. `postgresql+psycopg://user:pass@host:5432/site` |
| `SITE_ALLOWED_ORIGINS` | yes | — | comma separated browser origins; a wildcard is rejected |
| `SITE_REDIS_URL` | no | — | Redis URL for the shared limiter; when absent the process-local counter is used |
| `SITE_RATE_GET_PER_MINUTE` | no | `120` | GET requests allowed per IP per window |
| `SITE_RATE_POST_PER_MINUTE` | no | `10` | POST requests allowed per IP per window |
| `SITE_RATE_WINDOW_SECONDS` | no | `60` | fixed window length |
| `SITE_CACHE_MAX_AGE_SECONDS` | no | `300` | value used in `Cache-Control: public, max-age=...` |
| `SITE_MAX_REQUEST_BYTES` | no | `65536` | largest accepted POST body under `/api/site` |
| `SITE_TRUST_PROXY_HEADERS` | no | `false` | honour `X-Forwarded-For` when the peer is a trusted proxy |
| `SITE_TRUSTED_PROXIES` | when the above is on | — | comma separated CIDRs whose `X-Forwarded-For` is believed; required, else the app refuses to start |
| `SITE_RATE_LIMIT_PREFIX` | no | `site:rl` | Redis key prefix |

Tenant scope exists only in the environment. No route declares `org_id` or
`site_id`, so a query parameter with that name is simply not read; a POST body
carrying either field is rejected with `422` because the request models use
`extra="forbid"` instead of silently dropping data.

## Run

```bash
pip install -r requirements.txt
export SITE_ORG_ID=00000000-0000-4000-8000-0000000000a1
export SITE_SITE_ID=00000000-0000-4000-8000-0000000000b2
# Standard SQLAlchemy URL; supply the user, password and host of your deployment.
export SITE_DATABASE_URL='postgresql+psycopg://db-host:5432/member_site'
export SITE_ALLOWED_ORIGINS='https://www.member-site.test'
export SITE_REDIS_URL='redis://cache-host:6379/0'

alembic upgrade head
python scripts/seed_demo.py
uvicorn app.asgi:app --host 0.0.0.0 --port 8000
```

Interactive docs: `/api/site/docs`. Exported fragment: `docs/openapi-site.json`
(regenerate with `python scripts/export_openapi.py`).

## Routes

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/site/healthz` | liveness plus database probe and active limits |
| GET | `/api/site/pages` | paginated list of published pages (`limit` 1–50, `offset`) |
| GET | `/api/site/pages/{slug}` | one published page |
| GET | `/api/site/settings` | published site settings as a key/value list |
| POST | `/api/site/leads` | validates an enquiry and stores nothing (`202`), used to exercise the POST limit |

The write route also requires the custom header `X-Site-Client: site-web`
(any non-empty value up to 40 characters). Browser forms cannot set a custom
header, so a cross-site form post is rejected even though the endpoint is
anonymous; `422` is returned when the header is missing.

### Response envelope

```json
{"code": 0, "message": "ok", "data": {"items": [], "total": 0, "limit": 20, "offset": 0}}
```

Errors keep the same shape and reuse the HTTP status as `code`:

```json
{"code": 429, "message": "rate limit exceeded", "data": {"limit": 10, "window_seconds": 60, "retry_after_seconds": 42}}
```

## Visibility rule

`app/core/public_scope.py` is the only place that decides what is public:

```python
def public_scope_clause(model, settings):
    return and_(
        model.org_id == settings.org_id,
        model.site_id == settings.site_id,
        model.status == PUBLISHED,
        model.deleted_at.is_(None),
    )
```

Every list and detail query composes this clause, so a draft, an archived page,
a soft-deleted row, or a row belonging to another tenant can never appear.
Unknown and invisible slugs both return the same `404 page not found`, so the
existence of a draft is not leaked.

## Caching

* Every successful `GET` under `/api/site` returns
  `Cache-Control: public, max-age=300` and a strong `ETag`.
* The validator is `"<first 32 hex chars of SHA-256(media type + "\n" + body)>"`,
  34 characters in total. The media type is part of the digest, so the same
  bytes under a different content type never share a tag. It changes whenever a
  single byte of the representation changes, including ordering and counts.
* `If-None-Match` understands the exact tag, weak tags (`W/"..."`), comma
  separated lists and `*`. On a match the server answers `304 Not Modified`
  with the same `ETag`, the same `Cache-Control`, and no body.
* Error responses and POST responses are never marked public.

## Rate limiting

* Fixed window, one Redis counter per (method, client IP, window). Keys look
  like `site:rl:get:<ip>:<window_id>`.
* GET and POST use independent buckets, so a form flood cannot starve reads.
* The limiter is middleware keyed on the method and the `/api/site` prefix, not
  on individual routes: every POST under the prefix consumes the POST budget,
  including a path that returns `404`.
* The client IP is the socket peer. `X-Forwarded-For` is read only when
  `SITE_TRUST_PROXY_HEADERS=1` **and** the peer matches `SITE_TRUSTED_PROXIES`;
  otherwise a caller could spoof a new identity per request and bypass the cap.
* On rejection the response is `429` with `Retry-After` (seconds), plus
  `X-RateLimit-Limit`, `X-RateLimit-Remaining` and `X-RateLimit-Reset`.
* Successful responses carry the same `X-RateLimit-*` headers.
* If Redis is unreachable the limiter falls back to an in-process fixed window
  with the same limits and marks the response `X-RateLimit-Degraded: 1`. The cap
  stays in place instead of disappearing; with N workers the effective ceiling
  is N x limit until Redis returns. The same fallback is used when
  `SITE_REDIS_URL` is not configured.

## CORS

Only the origins listed in `SITE_ALLOWED_ORIGINS` are echoed back. Every entry
must be a bare `http(s)://host[:port]`: a wildcard, a path, userinfo or a
non-HTTP scheme (`null`, `file:`, `data:`) fails at start-up. Preflight requests are answered for `GET`, `POST` and
`OPTIONS`; `If-None-Match` and the required `X-Site-Client` header are allowed
request headers, and `ETag` plus the rate-limit headers are exposed to the
browser.

## Tests

Set a PostgreSQL 16 URL; the suite creates its own schema, runs the Alembic
migration into it, truncates between tests and drops the schema afterwards.
The schema name carries a random suffix so parallel runs on one database cannot
drop each other; set `SITE_TEST_SCHEMA` to pin it when reproducing a run.
`SITE_TEST_REDIS_URL` is optional: without it an in-process `fakeredis`
instance is used, with it the limiter runs against the real Redis.

```bash
export SITE_TEST_DATABASE_URL='postgresql+psycopg://db-host:5432/member_site_test'
export SITE_TEST_REDIS_URL='redis://cache-host:6379/5'
pytest -q
```

Coverage focuses on the acceptance criteria: hidden rows never surface, the
eleventh POST in a window is rejected with `Retry-After`, the ETag round trip
returns `304` with an empty body, and foreign tenant identifiers never widen
the result set.

## Data model

`site_pages`, `site_settings` and `site_leads` share the audit columns
`id (uuid)`, `org_id`, `site_id`, `created_at`, `created_by`, `updated_at`
and `deleted_at`. Deletion is soft; no route physically removes a row. Money,
where it appears in later iterations of this schema, is stored as integer minor
units (cents).

UUID defaults use `gen_random_uuid()`, which is part of core PostgreSQL since
version 13; no `pgcrypto` extension is required on PostgreSQL 16.

## Notes

* All names, slugs and settings in the seed script are fictional.
* No vendor SDK and no external service credential is required at runtime.
