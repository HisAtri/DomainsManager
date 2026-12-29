import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime

import dns.exception
import httpx

from domainsmanager_lookup._internal.cache.base import (
    DomainResponseCache,
    RegistryEndpointCache,
)
from domainsmanager_lookup._internal.cache.memory import (
    MemoryDomainResponseCache,
    MemoryRegistryEndpointCache,
)
from domainsmanager_lookup._internal.clients.base import (
    DnsEnrichmentClient,
    EndpointProvider,
    RegistryLookupClient,
)
from domainsmanager_lookup._internal.clients.dns import DnspythonClient
from domainsmanager_lookup._internal.clients.dns_config import parse_dns_upstreams
from domainsmanager_lookup._internal.clients.iana import IanaClient
from domainsmanager_lookup._internal.clients.rdap import RdapClient
from domainsmanager_lookup._internal.clients.whois import WhoisClient
from domainsmanager_lookup._internal.errors import (
    DomainManagerError,
    LookupFailedError,
    UpstreamRateLimitError,
)
from domainsmanager_lookup._internal.lifecycle import determine_expiration_status
from domainsmanager_lookup._internal.models.domain import (
    DNSSECInfo,
    DomainDates,
    DomainInfo,
    NormalizedDomain,
)
from domainsmanager_lookup._internal.models.registry import RegistryEndpoint
from domainsmanager_lookup._internal.models.response import (
    LookupProtocol,
    LookupResult,
    RawLookupResponse,
)
from domainsmanager_lookup._internal.normalization.domain import DomainNormalizer
from domainsmanager_lookup._internal.parsers.base import ResponseParser
from domainsmanager_lookup._internal.parsers.rdap import RdapParser
from domainsmanager_lookup._internal.parsers.whois import ProfiledWhoisParser
from domainsmanager_lookup._internal.whois_profiles.defaults import (
    build_default_whois_registry,
)
from domainsmanager_lookup.endpoint_gate import EndpointRequestGate, rdap_endpoint_key


class DomainLookupService:
    """域名标准化、缓存复用、端点发现、查询和解析的应用服务。"""

    def __init__(
        self,
        response_cache: DomainResponseCache | None = None,
        endpoint_cache: RegistryEndpointCache | None = None,
        normalizer: DomainNormalizer | None = None,
        endpoint_provider: EndpointProvider | None = None,
        clients: dict[LookupProtocol, RegistryLookupClient] | None = None,
        parsers: dict[LookupProtocol, ResponseParser] | None = None,
        protocol_order: tuple[LookupProtocol, ...] = ("rdap", "whois"),
        clock: Callable[[], datetime] | None = None,
        endpoint_gate: EndpointRequestGate | None = None,
        dns_client: DnsEnrichmentClient | None = None,
    ) -> None:
        self._responses = response_cache or MemoryDomainResponseCache()
        self._endpoints = endpoint_cache or MemoryRegistryEndpointCache()
        self._normalizer = normalizer or DomainNormalizer()
        # 当使用默认 HTTP 客户端时，在服务级共享单一 httpx.AsyncClient 连接池以复用 TCP/TLS 连接，
        # 并在服务关闭时统一释放连接池资源。
        self._owned_http_client: httpx.AsyncClient | None = None
        if endpoint_provider is None or clients is None:
            self._owned_http_client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=50, max_keepalive_connections=20)
            )
        self._endpoint_provider = endpoint_provider or IanaClient(
            http_client=self._owned_http_client
        )
        profile_registry = build_default_whois_registry()
        self._clients = (
            clients
            if clients is not None
            else {
                "rdap": RdapClient(http_client=self._owned_http_client),
                "whois": WhoisClient(profile_registry=profile_registry),
            }
        )
        self._parsers = (
            parsers
            if parsers is not None
            else {
                "rdap": RdapParser(),
                "whois": ProfiledWhoisParser(registry=profile_registry),
            }
        )
        self._protocol_order = protocol_order
        self._clock = clock or (lambda: datetime.now(UTC))
        self._endpoint_gate = endpoint_gate
        # 仅在默认生产装配（未注入自定义 clients）时自动启用真实 DNS 客户端，
        # 避免影响离线单元测试中注入 fake clients 的既有调用方。
        self._dns_client: DnsEnrichmentClient | None = (
            dns_client
            if dns_client is not None
            else (
                DnspythonClient(http_client=self._owned_http_client)
                if clients is None
                else None
            )
        )
        rdap_client = self._clients.get("rdap")
        if isinstance(rdap_client, RdapClient) and endpoint_gate is not None:
            rdap_client.endpoint_gate = endpoint_gate
        self._endpoint_locks: dict[str, asyncio.Lock] = {}

        missing = [
            protocol
            for protocol in protocol_order
            if protocol not in self._clients or protocol not in self._parsers
        ]
        if missing:
            raise ValueError(f"查询协议缺少 client 或 parser：{', '.join(missing)}")

    async def lookup(
        self,
        name: str,
        *,
        force_refresh: bool = False,
        refresh_endpoint: bool = False,
    ) -> LookupResult:
        domain = self._normalizer.normalize(name)
        errors: list[str] = []
        retry_times: list[datetime] = []

        if not force_refresh:
            for protocol in self._protocol_order:
                response = await self._responses.get_fresh(
                    domain.registrable_domain,
                    protocol,
                    self._clock(),
                    rdap_role="registry" if protocol == "rdap" else None,
                )
                if response is None and protocol == "rdap":
                    # Accept pre-role cache records and lightweight test clients
                    # while the v1 cache namespace ages out naturally.
                    response = await self._responses.get_fresh(
                        domain.registrable_domain,
                        protocol,
                        self._clock(),
                    )
                if response is not None:
                    try:
                        info = self._parse_response(protocol, response, domain)
                        info, registrar_response = await self._finalize_lookup(
                            protocol, domain, info, force_refresh=force_refresh
                        )
                        return LookupResult(
                            domain=domain,
                            info=info,
                            response=response,
                            registrar_response=registrar_response,
                            response_cache_hit=True,
                        )
                    except (DomainManagerError, ValueError, TypeError) as exc:
                        errors.append(f"{protocol} 缓存解析失败：{exc}")

        try:
            endpoint, endpoint_cache_hit = await self._get_endpoint(
                domain.public_suffix,
                domain,
                refresh_endpoint,
            )
        except (
            DomainManagerError,
            httpx.HTTPError,
            OSError,
            TimeoutError,
            ValueError,
        ) as exc:
            reason = (
                "temporary timeout"
                if isinstance(exc, (TimeoutError, httpx.TimeoutException))
                else str(exc)
            )
            errors.append(f"端点发现失败：{reason}")
            detail = "; ".join(errors)
            raise LookupFailedError(
                f"查询 {domain.registrable_domain} 失败：{detail}"
            ) from exc

        for protocol in self._protocol_order:
            if protocol == "rdap" and not endpoint.rdap_urls:
                continue
            if protocol == "whois" and not endpoint.whois_server:
                continue
            try:

                async def query_and_parse(
                    _protocol: LookupProtocol = protocol,
                ) -> tuple[RawLookupResponse, DomainInfo]:
                    response = await self._clients[_protocol].query(domain, endpoint)
                    try:
                        info = self._parse_response(_protocol, response, domain)
                    except (DomainManagerError, ValueError, TypeError):
                        mark_unusable = getattr(self._responses, "mark_unusable", None)
                        if mark_unusable is not None:
                            with suppress(Exception):
                                await mark_unusable(response, "response parsing failed")
                        raise
                    return response, info

                if self._endpoint_gate is None or isinstance(
                    self._clients[protocol], RdapClient
                ):
                    response, info = await query_and_parse()
                else:
                    response, info = await self._endpoint_gate.run(
                        protocol,
                        self._endpoint_key(protocol, domain, endpoint),
                        query_and_parse,
                    )
                record_id = None
                with suppress(Exception):
                    record_id = await self._responses.save(response)
                if record_id is not None:
                    response = response.model_copy(update={"record_id": record_id})
                info, registrar_response = await self._finalize_lookup(
                    protocol, domain, info, force_refresh=force_refresh
                )
                return LookupResult(
                    domain=domain,
                    info=info,
                    response=response,
                    registrar_response=registrar_response,
                    endpoint_cache_hit=endpoint_cache_hit,
                )
            except UpstreamRateLimitError as exc:
                errors.append(str(exc))
                if exc.retry_after is not None:
                    retry_times.append(exc.retry_after)
            except (
                DomainManagerError,
                httpx.HTTPError,
                OSError,
                TimeoutError,
                ValueError,
                TypeError,
            ) as exc:
                if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                    reason = "temporary timeout"
                elif isinstance(exc, (httpx.TransportError, OSError)):
                    # TCP 连接失败、对端重置或协议中断属于临时网络故障，应允许任务重试。
                    reason = f"temporary network error: {exc}"
                elif (
                    isinstance(exc, httpx.HTTPStatusError)
                    and 500 <= exc.response.status_code < 600
                ):
                    # 上游注册局 5xx 属于临时服务端故障，应允许任务按退避策略重试。
                    reason = f"temporary upstream HTTP {exc.response.status_code}"
                else:
                    reason = str(exc)
                errors.append(f"{protocol} 查询失败：{reason}")

        detail = "; ".join(errors) or "没有配置查询协议"
        raise LookupFailedError(
            f"查询 {domain.registrable_domain} 失败：{detail}",
            retry_after=min(retry_times) if retry_times else None,
        )

    def configure_dns_upstreams(self, raw: str) -> None:
        if self._dns_client is None:
            return
        self._dns_client.configure_upstreams(parse_dns_upstreams(raw))

    async def close(self) -> None:
        if isinstance(self._dns_client, DnspythonClient):
            await self._dns_client.close()
        if self._owned_http_client is not None:
            await self._owned_http_client.aclose()
            self._owned_http_client = None

    async def lookup_many(
        self,
        names: list[str],
        *,
        concurrency: int = 10,
        force_refresh: bool = False,
    ) -> list[LookupResult]:
        """按输入顺序批量查询域名，并限制同时进行的网络任务数。"""
        if concurrency < 1:
            raise ValueError("concurrency 必须大于 0")
        semaphore = asyncio.Semaphore(concurrency)

        async def limited_lookup(name: str) -> LookupResult:
            async with semaphore:
                return await self.lookup(name, force_refresh=force_refresh)

        return list(await asyncio.gather(*(limited_lookup(name) for name in names)))

    async def _get_endpoint(
        self,
        key: str,
        domain: NormalizedDomain,
        refresh: bool,
    ) -> tuple[RegistryEndpoint, bool]:
        if not refresh:
            cached = await self._endpoints.get_fresh(key, self._clock())
            if cached is not None:
                return cached, True

        lock = self._endpoint_locks.setdefault(key, asyncio.Lock())
        async with lock:
            if not refresh:
                cached = await self._endpoints.get_fresh(key, self._clock())
                if cached is not None:
                    return cached, True

            endpoint = await self._endpoint_provider.discover(domain)
            # 仅缓存完整的有效端点，避免部分发现失败的残缺结果污染长期缓存。
            if endpoint.is_fresh(endpoint.fetched_at):
                await self._endpoints.save(endpoint)
            return endpoint, False

    async def _finalize_lookup(
        self,
        protocol: LookupProtocol,
        domain: NormalizedDomain,
        info: DomainInfo,
        *,
        force_refresh: bool = False,
    ) -> tuple[DomainInfo, RawLookupResponse | None]:
        if protocol == "rdap":
            info, registrar_response = await self._enrich_rdap(
                domain, info, force_refresh=force_refresh
            )
        else:
            info, registrar_response = self._with_expiration_status(info), None
        if info.expiration_status != "released" and self._dns_client is not None:
            info = await self._enrich_dns(domain, info, force_refresh=force_refresh)
        return info, registrar_response

    async def _enrich_dns(
        self,
        domain: NormalizedDomain,
        info: DomainInfo,
        *,
        force_refresh: bool = False,
    ) -> DomainInfo:
        """按 fail-open 原则补全父区 DNSSEC（DS）与缺失的原始委派 NS。"""
        assert self._dns_client is not None
        updates: dict[str, object] = {}

        try:
            dnssec_enabled = await self._dns_client.query_dnssec_delegation(
                domain, force_refresh=force_refresh
            )
        except (
            OSError,
            TimeoutError,
            httpx.HTTPError,
            dns.exception.DNSException,
            ValueError,
        ):
            dnssec_enabled = None
        if isinstance(dnssec_enabled, bool):
            updates["dnssec"] = DNSSECInfo(enabled=dnssec_enabled)

        if not info.nameservers:
            try:
                delegation_ns = await self._dns_client.query_delegation_nameservers(
                    domain, force_refresh=force_refresh
                )
            except (
                OSError,
                TimeoutError,
                httpx.HTTPError,
                dns.exception.DNSException,
                ValueError,
            ):
                delegation_ns = []
            if delegation_ns:
                updates["nameservers"] = delegation_ns

        return info.model_copy(update=updates) if updates else info

    async def _enrich_rdap(
        self,
        domain: NormalizedDomain,
        registry_info: DomainInfo,
        *,
        force_refresh: bool = False,
    ) -> tuple[DomainInfo, RawLookupResponse | None]:
        """Fetch the registry-advertised registrar RDAP document when available."""
        if registry_info.expiration_status == "released":
            return registry_info, None
        related_url = registry_info.registrar_rdap_url
        client = self._clients.get("rdap")
        parser = self._parsers.get("rdap")
        if related_url is None or not isinstance(client, RdapClient) or parser is None:
            return self._with_expiration_status(registry_info), None
        try:
            # 强制刷新时跳过注册商 RDAP 缓存，避免域名续费后仍返回旧的 registrar_expires_at。
            response = (
                None
                if force_refresh
                else await self._responses.get_fresh(
                    domain.registrable_domain,
                    "rdap",
                    self._clock(),
                    rdap_role="registrar",
                )
            )
            if response is None:
                response = await client.query_related(domain, related_url)
                await self._responses.save(response)
            registrar_info = parser.parse(response, domain)
        except (
            DomainManagerError,
            httpx.HTTPError,
            OSError,
            TimeoutError,
            ValueError,
            TypeError,
        ):
            return self._with_expiration_status(registry_info), None

        dates = registry_info.dates.model_copy(
            update={
                "registrar_expires_at": (
                    registrar_info.dates.registrar_expires_at
                    or registrar_info.dates.expires_at
                    or registry_info.dates.registrar_expires_at
                    or registry_info.dates.expires_at
                ),
            }
        )
        return self._with_expiration_status(
            registry_info.model_copy(update={"dates": dates})
        ), response

    def _with_expiration_status(self, info: DomainInfo) -> DomainInfo:
        checked_at = self._clock()
        return info.model_copy(
            update={
                "expiration_status": determine_expiration_status(
                    registry_exists=True,
                    registry_expires_at=info.dates.registry_expires_at,
                    registrar_expires_at=info.dates.registrar_expires_at,
                    now=checked_at,
                ).value,
                "expiration_checked_at": checked_at,
            }
        )

    def _parse_response(
        self,
        protocol: LookupProtocol,
        response: RawLookupResponse,
        domain: NormalizedDomain,
    ) -> DomainInfo:
        parser = self._parsers[protocol]
        if (
            protocol == "rdap"
            and isinstance(parser, RdapParser)
            and parser.is_not_found_response(response)
        ):
            checked_at = self._clock()
            return DomainInfo(
                domain=domain.registrable_domain,
                dates=DomainDates(),
                dnssec=DNSSECInfo(),
                source="rdap",
                source_url=response.endpoint,
                expiration_status="released",
                expiration_checked_at=checked_at,
                fetched_at=response.fetched_at,
                parser_version=parser.VERSION,
            )
        return parser.parse(response, domain)

    @classmethod
    def _endpoint_key(
        cls,
        protocol: LookupProtocol,
        domain: NormalizedDomain,
        endpoint: RegistryEndpoint,
    ) -> str:
        if protocol == "whois":
            server = (endpoint.whois_server or "").rstrip(".").casefold()
            return f"{server}:43"
        return rdap_endpoint_key(endpoint.rdap_urls[0])
