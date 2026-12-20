"""Matter and membership schemas."""

from pydantic import BaseModel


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
