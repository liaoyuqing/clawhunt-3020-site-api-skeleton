"""Create the public site tables.

Revision ID: 0001_site_public
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_site_public"
down_revision = None
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
NOW = sa.text("now()")


def _business_columns() -> list[sa.Column]:
    """Columns every business table carries."""

    return [
        sa.Column("id", UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("org_id", UUID, nullable=False),
        sa.Column("site_id", UUID, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("created_by", sa.String(64), nullable=False, server_default=sa.text("'anonymous'")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "site_pages",
        *_business_columns(),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("summary", sa.String(500), nullable=True),
        sa.Column("body", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'draft'")),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("org_id", "site_id", "slug", name="uq_site_pages_scope_slug"),
    )
    op.create_index(
        "ix_site_pages_public_lookup", "site_pages", ["org_id", "site_id", "status", "deleted_at"]
    )

    op.create_table(
        "site_settings",
        *_business_columns(),
        sa.Column("setting_key", sa.String(80), nullable=False),
        sa.Column(
            "value_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'draft'")),
        sa.UniqueConstraint("org_id", "site_id", "setting_key", name="uq_site_settings_scope_key"),
    )
    op.create_index(
        "ix_site_settings_public_lookup", "site_settings", ["org_id", "site_id", "status", "deleted_at"]
    )

    op.create_table(
        "site_leads",
        *_business_columns(),
        sa.Column("contact_name", sa.String(80), nullable=False),
        sa.Column("contact", sa.String(120), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("source", sa.String(40), nullable=False, server_default=sa.text("'site'")),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'new'")),
    )
    op.create_index("ix_site_leads_scope_created", "site_leads", ["org_id", "site_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_site_leads_scope_created", table_name="site_leads")
    op.drop_table("site_leads")
    op.drop_index("ix_site_settings_public_lookup", table_name="site_settings")
    op.drop_table("site_settings")
    op.drop_index("ix_site_pages_public_lookup", table_name="site_pages")
    op.drop_table("site_pages")
