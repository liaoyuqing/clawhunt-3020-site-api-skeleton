"""Request models.  Tenant identifiers are deliberately absent.

extra="forbid" turns an org_id or site_id in the body into a 422 instead of
silently accepting an enquiry that carries a field the contract never offered.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class LeadCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    contact: str = Field(min_length=3, max_length=120)
    message: str = Field(min_length=1, max_length=1000)
    source: str = Field(default="site", max_length=40)
