"""The single public visibility filter.

Every public read must go through apply_public_scope.  Keeping the predicate
in one place means a later page endpoint cannot forget one of the four
conditions (tenant, site, published status, soft delete).
"""

from __future__ import annotations

from sqlalchemy import Select, select

from app.config import Settings

PUBLISHED = "published"


def public_scope_clause(model, settings: Settings) -> tuple:
    """Return the four predicates that define a publicly visible row."""

    return (
        model.org_id == settings.org_id,
        model.site_id == settings.site_id,
        model.status == PUBLISHED,
        model.deleted_at.is_(None),
    )


def apply_public_scope(statement: Select, model, settings: Settings) -> Select:
    """Append the public visibility predicates to an existing SELECT."""

    return statement.where(*public_scope_clause(model, settings))


def public_select(model, settings: Settings) -> Select:
    """Start a SELECT that can only ever see public rows of this site."""

    return apply_public_scope(select(model), model, settings)
