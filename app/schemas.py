"""Request models.  Tenant identifiers are deliberately absent.

extra="ignore" is explicit: a client that posts org_id or site_id gets a
successful enquiry, but the value is dropped before it can reach the database.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class LeadCreate(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    contact: str = Field(min_length=3, max_length=120)
    message: str = Field(min_length=1, max_length=1000)
    source: str = Field(default="site", max_length=40)
