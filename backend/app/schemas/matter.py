"""Client, matter, and membership schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ClientSummary(BaseModel):
    id: str
    firm_id: str
    firm_name: str
    name: str
    created_at: datetime


class ClientCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    firm_id: str | None = Field(default=None, max_length=64)


class MatterCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    reference: str | None = Field(default=None, max_length=64)
    client_id: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=4000)
    status: Literal["active", "open"] = "active"
    firm_id: str | None = Field(default=None, max_length=64)


class MatterSummary(BaseModel):
    id: str
    name: str
    firm_id: str
    firm_name: str
    status: str
    role: str


class MatterDetail(BaseModel):
    id: str
    name: str
    description: str
    firm_id: str
    firm_name: str
    client_name: str | None
    status: str
    role: str
    permissions: list[str]


class MatterMemberItem(BaseModel):
    user_id: str
    full_name: str
    email: str
    role: str
    status: str
