"""ORM models for the public site route group.

Every business table carries the shared columns required by the platform
convention: id (UUID), org_id, site_id, created_at, created_by, updated_at
and deleted_at (soft delete).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class BusinessRecord:
    """Shared columns.  deleted_at is set instead of deleting rows."""

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("'anonymous'")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SitePage(BusinessRecord, Base):
    __tablename__ = "site_pages"
    __table_args__ = (
        UniqueConstraint("org_id", "site_id", "slug", name="uq_site_pages_scope_slug"),
        Index("ix_site_pages_public_lookup", "org_id", "site_id", "status", "deleted_at"),
    )

    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str | None] = mapped_column(String(500), nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'draft'"))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SiteSetting(BusinessRecord, Base):
    __tablename__ = "site_settings"
    __table_args__ = (
        UniqueConstraint("org_id", "site_id", "setting_key", name="uq_site_settings_scope_key"),
        Index("ix_site_settings_public_lookup", "org_id", "site_id", "status", "deleted_at"),
    )

    setting_key: Mapped[str] = mapped_column(String(80), nullable=False)
    value_json: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'draft'"))


class SiteLead(BusinessRecord, Base):
    """Inbound enquiry.  Write-only through the public API (demo for POST)."""

    __tablename__ = "site_leads"
    __table_args__ = (Index("ix_site_leads_scope_created", "org_id", "site_id", "created_at"),)

    contact_name: Mapped[str] = mapped_column(String(80), nullable=False)
    contact: Mapped[str] = mapped_column(String(120), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(40), nullable=False, server_default=text("'site'"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'new'"))
