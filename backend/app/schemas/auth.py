"""Authentication request/response schemas."""

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=255)


class FirmSummary(BaseModel):
    id: str
    name: str
    role: str


class UserSummary(BaseModel):
    id: str
    email: str
    full_name: str
    firms: list[FirmSummary]


class LoginResponse(BaseModel):
    user: UserSummary


class LogoutResponse(BaseModel):
    status: str


class PasswordResetRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)


class PasswordResetConfirmRequest(BaseModel):
    token: str = Field(min_length=16, max_length=255)
    new_password: str = Field(min_length=12, max_length=255)


class PasswordResetResponse(BaseModel):
    status: str
    message: str
