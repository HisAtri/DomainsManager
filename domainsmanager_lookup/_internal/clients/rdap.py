import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from domainsmanager_lookup._internal.errors import (
    ProtocolUnavailableError,
    UpstreamRateLimitError,
)
from domainsmanager_lookup._internal.models.domain import NormalizedDomain
from domainsmanager_lookup._internal.models.registry import RegistryEndpoint
from domainsmanager_lookup._internal.models.response import (
    RawLookupResponse,
    RdapResponseRole,
)
from domainsmanager_lookup.endpoint_gate import EndpointRequestGate, rdap_endpoint_key

DEFAULT_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_RETRY_AFTER_DELAY = timedelta(hours=1)


class RdapClient:
    def __init__(
        self,
        http_client: httpx.AsyncClient | None = None,
        timeout: float = 20.0,
        cache_ttl: timedelta = timedelta(hours=6),
        not_found_cache_ttl: timedelta = timedelta(minutes=30),
        endpoint_gate: EndpointRequestGate | None = None,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> None:
        self._http_client = http_client
        self._timeout = timeout
        self._cache_ttl = cache_ttl
        self._not_found_cache_ttl = not_found_cache_ttl
        self.endpoint_gate = endpoint_gate
        self._max_response_bytes = max_response_bytes

    async def query(
        self,
        domain: NormalizedDomain,
        endpoint: RegistryEndpoint,
    ) -> RawLookupResponse:
        if not endpoint.rdap_urls:
            raise ProtocolUnavailableError(
                f"{domain.public_suffix} 没有可用的 RDAP 端点"
            )

        url = f"{endpoint.rdap_urls[0].rstrip('/')}/domain/{domain.registrable_domain}"
        return await self._query_url(
            domain, url, role="registry", follow_redirects=True
        )

    async def query_related(
        self,
        domain: NormalizedDomain,
        url: str,
    ) -> RawLookupResponse:
        self._validate_related_url(url)
        return await self._query_url(
            domain, url, role="registrar", follow_redirects=False
        )

    async def _query_url(
        self,
        domain: NormalizedDomain,
        url: str,
        *,
        role: RdapResponseRole,
        follow_redirects: bool,
    ) -> RawLookupResponse:
        max_redirects = (
            self._http_client.max_redirects if self._http_client is not None else 20
        )
        for hop in range(max_redirects + 1):
            if self.endpoint_gate is None:
                response = await self._get_checked(url)
            else:
                response = await self.endpoint_gate.run(
                    "rdap",
                    rdap_endpoint_key(url),
                    lambda url=url: self._get_checked(url),
                )
            if not follow_redirects or response.next_request is None:
                break
            if hop == max_redirects:
                raise httpx.TooManyRedirects(
                    "Exceeded maximum allowed redirects", request=response.request
                )
            url = str(response.next_request.url)
        now = datetime.now(UTC)
        if response.status_code != 404:
            response.raise_for_status()
        return RawLookupResponse(
            domain=domain.registrable_domain,
            protocol="rdap",
            endpoint=url,
            body=response.text,
            status_code=response.status_code,
            content_type=response.headers.get("content-type"),
            fetched_at=now,
            expires_at=now
            + (
                self._not_found_cache_ttl
                if response.status_code == 404
                else self._cache_ttl
            ),
            rdap_role=role,
        )

    async def _get_checked(self, url: str) -> httpx.Response:
        response = await self._get(url, follow_redirects=False)
        if response.status_code == 429 or (
            response.status_code == 503 and "retry-after" in response.headers
        ):
            raise UpstreamRateLimitError(
                "rdap",
                url,
                retry_after=self._parse_retry_after(
                    response.headers.get("retry-after"), datetime.now(UTC)
                ),
            )
        return response

    async def _get(self, url: str, *, follow_redirects: bool) -> httpx.Response:
        headers = {"accept": "application/rdap+json, application/json"}
        if self._http_client is not None:
            return await self._stream_bounded(
                self._http_client,
                url,
                headers=headers,
                follow_redirects=follow_redirects,
            )
        async with httpx.AsyncClient(follow_redirects=follow_redirects) as client:
            return await self._stream_bounded(
                client, url, headers=headers, follow_redirects=follow_redirects
            )

    async def _stream_bounded(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        headers: dict[str, str],
        follow_redirects: bool,
    ) -> httpx.Response:
        # 与 WHOIS 客户端一致限制单次响应体为 2 MiB，同时施加整次请求总耗时上限，防止慢速滴流长期占用 Worker。
        async with asyncio.timeout(self._timeout):
            async with client.stream(
                "GET",
                url,
                headers=headers,
                timeout=self._timeout,
                follow_redirects=follow_redirects,
            ) as response:
                content_length = response.headers.get("content-length")
                if content_length is not None:
                    try:
                        declared = int(content_length)
                    except ValueError:
                        declared = 0
                    if declared > self._max_response_bytes:
                        raise ProtocolUnavailableError("RDAP 响应体超过允许上限")
                buffer = bytearray()
                async for chunk in response.aiter_bytes():
                    buffer.extend(chunk)
                    if len(buffer) > self._max_response_bytes:
                        raise ProtocolUnavailableError("RDAP 响应体超过允许上限")
                # aiter_bytes() 已完成内容解压，重建 Response 时必须剥离已消费的传输头，
                # 否则 httpx.Response.__init__ 会再次解压明文并抛出 DecodingError。
                headers = [
                    (key, value)
                    for key, value in response.headers.multi_items()
                    if key.lower()
                    not in {"content-encoding", "content-length", "transfer-encoding"}
                ]
                result = httpx.Response(
                    status_code=response.status_code,
                    headers=headers,
                    content=bytes(buffer),
                    request=response.request,
                )
                # httpx 将重定向目标保存在实例属性 next_request 上，重建 Response 时需显式保留。
                result.next_request = response.next_request
                return result

    @staticmethod
    def _validate_related_url(url: str) -> None:
        parsed = urlsplit(url)
        if (
            parsed.scheme.casefold() != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 443}
        ):
            raise ProtocolUnavailableError("注册局提供的注册商 RDAP 链接不安全")

    @staticmethod
    def _parse_retry_after(value: str | None, now: datetime) -> datetime | None:
        if value is None:
            return None
        max_retry_at = now + MAX_RETRY_AFTER_DELAY
        try:
            seconds = int(value.strip())
        except ValueError:
            try:
                parsed = parsedate_to_datetime(value)
            except (TypeError, ValueError, OverflowError):
                return None
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return min(max(now, parsed.astimezone(UTC)), max_retry_at)
        try:
            return min(now + timedelta(seconds=max(0, seconds)), max_retry_at)
        except OverflowError:
            return max_retry_at
