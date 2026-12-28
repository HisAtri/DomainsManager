from typing import Protocol

from domainsmanager_lookup._internal.clients.dns_config import DnsUpstream
from domainsmanager_lookup._internal.models.domain import NormalizedDomain
from domainsmanager_lookup._internal.models.registry import RegistryEndpoint
from domainsmanager_lookup._internal.models.response import RawLookupResponse


class EndpointProvider(Protocol):
    async def discover(self, domain: NormalizedDomain) -> RegistryEndpoint: ...


class RegistryLookupClient(Protocol):
    async def query(
        self,
        domain: NormalizedDomain,
        endpoint: RegistryEndpoint,
    ) -> RawLookupResponse: ...


class DnsEnrichmentClient(Protocol):
    def configure_upstreams(self, upstreams: tuple[DnsUpstream, ...]) -> None: ...

    async def query_dnssec_delegation(
        self,
        domain: NormalizedDomain,
        *,
        force_refresh: bool = False,
    ) -> bool | None: ...

    async def query_delegation_nameservers(
        self,
        domain: NormalizedDomain,
        *,
        force_refresh: bool = False,
    ) -> list[str]: ...
