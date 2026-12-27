from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AdminUserResponse(StrictModel):
    id: UUID
    username: str
    email: EmailStr | None
    role: Literal["user", "admin"]
    status: Literal["active", "banned"]
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime
    domain_count: int = Field(ge=0)
    banned_at: datetime | None
    ban_reason: str | None


class AdminUserSummaryResponse(StrictModel):
    total: int = Field(ge=0)
    admins: int = Field(ge=0)
    banned: int = Field(ge=0)


class AdminUserPageResponse(StrictModel):
    items: list[AdminUserResponse]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
    summary: AdminUserSummaryResponse


class AdminCreateUserRequest(StrictModel):
    username: str = Field(min_length=3, max_length=128)
    password: str = Field(min_length=6, max_length=256)
    email: EmailStr | None = None
    role: Literal["user", "admin"] = "user"


class AdminUpdateUserRequest(StrictModel):
    email: EmailStr | None = None
    role: Literal["user", "admin"] | None = None


class AdminResetPasswordRequest(StrictModel):
    new_password: str = Field(min_length=6, max_length=256)


class BanUserRequest(StrictModel):
    reason: str = Field(min_length=3, max_length=512)


class AdminSessionResponse(StrictModel):
    id: UUID
    created_at: datetime
    last_seen_at: datetime
    absolute_expires_at: datetime
    revoked_at: datetime | None
    revoke_reason: str | None


class AdminSessionPageResponse(StrictModel):
    items: list[AdminSessionResponse]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)


class AntiBotEscapeAdminOption(StrictModel):
    id: UUID
    username: str


class AntiBotEscapeResponse(StrictModel):
    enabled: bool
    path: str | None
    url: str | None
    target_user_id: UUID | None
    target_username: str | None
    created_at: datetime | None
    admin_options: list[AntiBotEscapeAdminOption]


class UpdateAntiBotEscapeRequest(StrictModel):
    target_user_id: UUID
    regenerate: bool = False
