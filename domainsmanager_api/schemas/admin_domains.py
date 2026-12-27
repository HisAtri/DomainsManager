from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from domainsmanager_api.schemas.domains import (
    DomainIdentityResponse,
    StrictModel,
)
from domainsmanager_api.schemas.tasks import DomainCheckResponse


class UserReferenceResponse(StrictModel):
    id: UUID
    username: str


class AdminManagedDomainResponse(StrictModel):
    id: UUID
    identity: DomainIdentityResponse
    monitor_enabled: bool
    renewal_mode: Literal["automatic", "manual", "unknown"] | None
    notes: str | None
    last_outcome: str | None
    registrar_expires_at: datetime | None
    expiration_status: Literal[
        "active", "grace_period", "expired", "released", "unknown"
    ]
    expiration_checked_at: datetime | None
    version: int = Field(ge=1)
    created_at: datetime
    updated_at: datetime
    owner: UserReferenceResponse
    deleted_at: datetime | None
    deleted_by_user_id: UUID | None


class AdminDomainSummaryResponse(StrictModel):
    total: int = Field(ge=0)
    monitored: int = Field(ge=0)
    deleted: int = Field(ge=0)


class AdminDomainPageResponse(StrictModel):
    items: list[AdminManagedDomainResponse]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
    summary: AdminDomainSummaryResponse


class AdminUpdateDomainRequest(StrictModel):
    monitor_enabled: bool | None = None
    renewal_mode: Literal["automatic", "manual", "unknown"] | None = None
    notes: str | None = Field(default=None, max_length=5000)


class AdminRefreshDomainRequest(StrictModel):
    force_refresh: bool = True


class CheckStatisticsResponse(StrictModel):
    count_by_outcome: dict[str, int]


class AdminDomainCheckResponse(DomainCheckResponse):
    domain_name: str


class AdminDomainCheckPageResponse(StrictModel):
    items: list[AdminDomainCheckResponse]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
    statistics: CheckStatisticsResponse


class RefreshTaskMetricsResponse(StrictModel):
    queued: int = Field(ge=0)
    running: int = Field(ge=0)
    expired_leases: int = Field(ge=0)


class NotificationOutboxMetricsResponse(StrictModel):
    pending: int = Field(ge=0)
    running: int = Field(ge=0)
    dead_letter: int = Field(ge=0)
    expired_leases: int = Field(ge=0)


class OperationalMetricsResponse(StrictModel):
    generated_at: datetime
    refresh_tasks: RefreshTaskMetricsResponse
    notification_outbox: NotificationOutboxMetricsResponse
    overdue_monitored_domains: int = Field(ge=0)


class SecurityAuditEventResponse(StrictModel):
    id: UUID
    event_type: str
    actor_user_id: UUID | None
    actor_username: str | None
    target_type: str | None
    target_id: UUID | None
    target_name: str | None
    request_id: str | None = None
    event_metadata: dict[str, object] = Field(default_factory=dict)
    occurred_at: datetime


class SecurityAuditEventPageResponse(StrictModel):
    items: list[SecurityAuditEventResponse]
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
