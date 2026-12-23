"""Invitation schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class InvitationCreateRequest(BaseModel):
    invited_email: str = Field(min_length=3, max_length=255)
    role: Literal["editor", "invited_reviewer"]
    expires_in_hours: int | None = Field(default=None, ge=1, le=720)


class InvitationCreateResponse(BaseModel):
    id: str
    firm_id: str
    matter_id: str
    invited_email: str
    role: str
    expires_at: datetime
    token: str  # Returned once on creation; never stored in plaintext.


class InvitationAcceptRequest(BaseModel):
    token: str = Field(min_length=16, max_length=256)


class InvitationAcceptResponse(BaseModel):
    status: str
    firm_id: str
    firm_name: str | None = None
    matter_id: str
    matter_name: str | None = None
    role: str
