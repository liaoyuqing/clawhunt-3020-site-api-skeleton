"""Public site routes.  Every response is anonymous and read-mostly.

Reads always start from app.core.public_scope.public_select, so a draft, an
archived page, a soft-deleted row or another tenant's row is invisible by
construction rather than by an endpoint level filter.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.config import Settings
from app.core.envelope import ok
from app.core.public_scope import public_scope_clause, public_select
from app.models import SiteLead, SitePage, SiteSetting
from app.schemas import LeadCreate

router = APIRouter(tags=["site"])


def _settings(request: Request) -> Settings:
    return request.app.state.settings


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _page_summary(page: SitePage) -> dict[str, Any]:
    return {
        "slug": page.slug,
        "title": page.title,
        "summary": page.summary,
        "sort_order": page.sort_order,
        "published_at": _iso(page.published_at),
        "updated_at": _iso(page.updated_at),
    }


def _page_detail(page: SitePage) -> dict[str, Any]:
    data = _page_summary(page)
    data["body"] = page.body
    return data


@router.get("/healthz", summary="Liveness probe for the public site group")
def healthz(request: Request, db: Session = Depends(get_db)) -> Any:
    settings = _settings(request)
    db.execute(text("SELECT 1"))
    limiter = request.app.state.limiter
    return ok(
        {
            "status": "ok",
            "service": "site-api",
            "version": "1.0.0",
            "database": "ok",
            "rate_limit": "ok" if limiter.ping() else "degraded",
            "site": {"org_id": str(settings.org_id), "site_id": str(settings.site_id)},
        }
    )


@router.get("/pages", summary="Published pages of this site")
def list_pages(
    request: Request,
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=10000),
    db: Session = Depends(get_db),
) -> Any:
    settings = _settings(request)
    statement = public_select(SitePage, settings)
    total = db.scalar(
        select(func.count()).select_from(SitePage).where(*public_scope_clause(SitePage, settings))
    )
    rows = db.scalars(
        statement.order_by(SitePage.sort_order, SitePage.slug).limit(limit).offset(offset)
    ).all()
    return ok(
        {
            "items": [_page_summary(row) for row in rows],
            "total": int(total or 0),
            "limit": limit,
            "offset": offset,
        }
    )


@router.get("/pages/{slug}", summary="One published page")
def get_page(slug: str, request: Request, db: Session = Depends(get_db)) -> Any:
    settings = _settings(request)
    page = db.scalars(public_select(SitePage, settings).where(SitePage.slug == slug)).first()
    if page is None:
        raise HTTPException(status_code=404, detail="page not found")
    return ok(_page_detail(page))


@router.get("/settings", summary="Published public settings")
def list_settings(request: Request, db: Session = Depends(get_db)) -> Any:
    settings = _settings(request)
    rows = db.scalars(
        public_select(SiteSetting, settings).order_by(SiteSetting.setting_key)
    ).all()
    return ok(
        {
            "items": [
                {
                    "key": row.setting_key,
                    "value": row.value_json,
                    "updated_at": _iso(row.updated_at),
                }
                for row in rows
            ]
        }
    )


@router.post("/leads", status_code=201, summary="Submit an enquiry (rate limited)")
def create_lead(
    payload: LeadCreate,
    request: Request,
    x_site_client: str = Header(
        min_length=1,
        max_length=40,
        alias="X-Site-Client",
        description="Required custom header; browser forms cannot set it, which blocks CSRF.",
    ),
    db: Session = Depends(get_db),
) -> Any:
    settings = _settings(request)
    lead = SiteLead(
        org_id=settings.org_id,
        site_id=settings.site_id,
        created_by="anonymous",
        contact_name=payload.name,
        contact=payload.contact,
        message=payload.message,
        source=payload.source,
        status="new",
    )
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return ok(
        {"id": str(lead.id), "status": lead.status, "created_at": _iso(lead.created_at)},
        status_code=201,
    )
