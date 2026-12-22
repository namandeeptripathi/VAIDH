"""Authentication and workspace onboarding request/response schemas."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.security.passwords import validate_password_strength


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=255)


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=1, max_length=255)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=255)
    password_confirm: str = Field(min_length=1, max_length=255)


class FirmSummary(BaseModel):
    id: str
    name: str
    role: str


class UserSummary(BaseModel):
    id: str
    email: str
    full_name: str
    firms: list[FirmSummary]
    needs_onboarding: bool = False


class LoginResponse(BaseModel):
    user: UserSummary
    csrf_token: str | None = None


class LogoutResponse(BaseModel):
    status: str


class CsrfTokenResponse(BaseModel):
    csrf_token: str


class WorkspaceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)


class WorkspaceCreateResponse(BaseModel):
    firm: FirmSummary
    user: UserSummary


class PasswordResetRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)


class PasswordResetConfirmRequest(BaseModel):
    token: str = Field(min_length=16, max_length=255)
    new_password: str = Field(min_length=12, max_length=255)

    @field_validator("new_password")
    @classmethod
    def _validate_new_password(cls, value: str) -> str:
        error = validate_password_strength(value)
        if error is not None:
            raise ValueError(error)
        return value


class PasswordResetResponse(BaseModel):
    status: str
    message: str


class DemoAccountInfo(BaseModel):
    name: str
    email: str
    role: str
    firm_name: str


class DemoStatusResponse(BaseModel):
    demo_mode_enabled: bool
    accounts: list[DemoAccountInfo] = Field(default_factory=list)
