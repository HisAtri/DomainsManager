from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

from domainsmanager_lookup._internal.cache.serialization import (
    SCHEMA_VERSION,
    decode_datetime,
    decode_payload,
)


@dataclass(frozen=True, slots=True)
class RawLookupPayload:
    protocol: Literal["rdap", "whois"]
    endpoint: str
    fetched_at: datetime
    body: str
    status_code: int | None = None
    content_type: str | None = None


def decode_stored_raw_response(
    payload: bytes,
    payload_codec: str,
    schema_version: int,
) -> RawLookupPayload:
    """将持久化层存储的原始查询记录解码为对外只读载荷，避免外层直接依赖内部序列化实现。"""
    if schema_version != SCHEMA_VERSION:
        raise ValueError(f"unsupported response cache schema: {schema_version}")
    data = decode_payload(payload, payload_codec)
    protocol = data.get("protocol")
    if protocol not in {"rdap", "whois"}:
        raise ValueError(f"unsupported lookup protocol: {protocol}")
    endpoint = data.get("endpoint")
    body = data.get("body")
    fetched_at = decode_datetime(data.get("fetched_at"))
    if not isinstance(endpoint, str) or not isinstance(body, str) or fetched_at is None:
        raise ValueError("stored raw response is missing required fields")
    status_code = data.get("status_code")
    content_type = data.get("content_type")
    return RawLookupPayload(
        protocol=protocol,
        endpoint=endpoint,
        fetched_at=fetched_at,
        body=body,
        status_code=status_code if isinstance(status_code, int) else None,
        content_type=content_type if isinstance(content_type, str) else None,
    )


@dataclass(frozen=True, slots=True)
class StoredLookupRecord:
    record_id: UUID
    namespace: str
    cache_key: str
    schema_version: int
    payload: bytes
    payload_codec: str
    content_hash: str
    observed_at: datetime
    fresh_until: datetime
    stale_until: datetime | None = None
    retry_after: datetime | None = None
    record_kind: str = "success"
    protocol: str | None = None
    endpoint: str | None = None
    status_code: int | None = None


@dataclass(frozen=True, slots=True)
class RefreshLease:
    namespace: str
    cache_key: str
    token: UUID
    owner: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class EndpointGateLease:
    protocol: str
    endpoint: str
    token: UUID
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class EndpointGateState:
    blocked_until: datetime | None
    lease_until: datetime | None
    failure_count: int


def endpoint_retry_delay(
    failures: int, base: timedelta, maximum: timedelta
) -> timedelta:
    """Saturate before multiplying, including after a prolonged upstream outage."""
    delay = min(base, maximum)
    if delay <= timedelta(0):
        return timedelta(0)
    for _ in range(max(0, failures - 1)):
        if delay >= maximum - delay:
            return maximum
        delay += delay
    return delay


@runtime_checkable
class LookupStore(Protocol):
    async def get_current(
        self,
        namespace: str,
        cache_key: str,
    ) -> StoredLookupRecord | None: ...

    async def publish(self, record: StoredLookupRecord) -> UUID: ...

    async def mark_unusable(self, record_id: UUID, reason: str) -> None: ...

    async def try_acquire_lease(
        self,
        namespace: str,
        cache_key: str,
        owner: str,
        ttl: timedelta,
    ) -> RefreshLease | None: ...

    async def release_lease(self, lease: RefreshLease) -> None: ...

    async def try_acquire_endpoint_gate(
        self,
        protocol: str,
        endpoint: str,
        owner: str,
        ttl: timedelta,
    ) -> EndpointGateLease | None: ...

    async def get_endpoint_gate_state(
        self, protocol: str, endpoint: str
    ) -> EndpointGateState | None: ...

    async def release_endpoint_gate(
        self, lease: EndpointGateLease, *, succeeded: bool
    ) -> None: ...

    async def renew_endpoint_gate(
        self, lease: EndpointGateLease, ttl: timedelta
    ) -> bool: ...

    async def block_endpoint_gate(
        self,
        lease: EndpointGateLease,
        *,
        retry_after: datetime | None,
        retry_base: timedelta,
        retry_max: timedelta,
    ) -> datetime: ...
