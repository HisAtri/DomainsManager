from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DomainIdentityResponse(StrictModel):
    ascii_name: str
    unicode_name: str
    registrable_domain: str
    public_suffix: str
    tld: str


class ManagedDomainResponse(StrictModel):
    id: UUID
    identity: DomainIdentityResponse
    monitor_enabled: bool
    renewal_mode: Literal["automatic", "manual", "unknown"] | None
    notes: str | None
    registered_at: datetime | None
    expires_at: datetime | None
    registry_expires_at: datetime | None
    registrar_expires_at: datetime | None
    expiration_status: Literal[
        "active", "grace_period", "expired", "released", "unknown"
    ]
    expiration_checked_at: datetime | None
    registrar_rdap_url: str | None
    registry_updated_at: datetime | None
    dnssec_enabled: bool | None
    version: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime


class CreateDomainRequest(StrictModel):
    name: str = Field(min_length=1, max_length=253)
    monitor_enabled: bool = True
    turnstile_token: str | None = Field(default=None, max_length=4096)


class CreateDomainResult(StrictModel):
    domain: ManagedDomainResponse


class UpdateDomainRequest(StrictModel):
    monitor_enabled: bool | None = None
    renewal_mode: Literal["automatic", "manual", "unknown"] | None = None
    notes: str | None = Field(default=None, max_length=5000)


class DomainPageResponse(StrictModel):
    items: list[ManagedDomainResponse]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)


class DomainListParameters(StrictModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)
    query: str | None = Field(default=None, max_length=253)
    monitor_enabled: bool | None = None
    expires_from: datetime | None = None
    expires_to: datetime | None = None
    last_outcome: str | None = Field(default=None, max_length=32)
    sort: Literal[
        "created_at",
        "-created_at",
        "name",
        "-name",
        "expires_at",
        "-expires_at",
        "last_check_at",
        "-last_check_at",
    ] = "-created_at"
    lifecycle: Literal["expiring", "expired"] | None = None

    @model_validator(mode="after")
    def validate_expiry_range(self) -> DomainListParameters:
        # 统一将无时区查询时间按 UTC 规范化，避免混传 naive/aware 时区触发 TypeError (HTTP 500)。
        if self.expires_from is not None:
            self.expires_from = (
                self.expires_from.replace(tzinfo=UTC)
                if self.expires_from.tzinfo is None
                else self.expires_from.astimezone(UTC)
            )
        if self.expires_to is not None:
            self.expires_to = (
                self.expires_to.replace(tzinfo=UTC)
                if self.expires_to.tzinfo is None
                else self.expires_to.astimezone(UTC)
            )
        if (
            self.expires_from is not None
            and self.expires_to is not None
            and self.expires_from > self.expires_to
        ):
            raise ValueError("expires_from must not be after expires_to")
        if self.lifecycle is not None and (
            self.expires_from is not None or self.expires_to is not None
        ):
            raise ValueError(
                "lifecycle cannot be combined with expires_from or expires_to"
            )
        return self


class DomainStatsResponse(StrictModel):
    managed: int = Field(ge=0)
    monitored: int = Field(ge=0)
    expiring: int = Field(ge=0)
    expired: int = Field(ge=0)
    warning_days: int = Field(ge=0, le=365)
