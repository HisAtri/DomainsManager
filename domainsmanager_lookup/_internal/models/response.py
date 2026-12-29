from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from domainsmanager_lookup._internal.models.domain import DomainInfo, NormalizedDomain

LookupProtocol = Literal["rdap", "whois"]
RdapResponseRole = Literal["registry", "registrar"]


class RawLookupResponse(BaseModel):
    """可持久化的原始 RDAP/WHOIS 响应。"""

    domain: str
    protocol: LookupProtocol
    endpoint: str
    body: str
    fetched_at: datetime
    expires_at: datetime
    status_code: int | None = None
    content_type: str | None = None
    rdap_role: RdapResponseRole | None = None
    # 指向持久化层 lookup_record.id，仅用于关联检查记录，不参与响应正文序列化与内容哈希。
    record_id: UUID | None = None

    def is_fresh(self, now: datetime) -> bool:
        return self.expires_at > now


class LookupResult(BaseModel):
    domain: NormalizedDomain
    info: DomainInfo
    response: RawLookupResponse
    registrar_response: RawLookupResponse | None = None
    response_cache_hit: bool = False
    endpoint_cache_hit: bool = False
