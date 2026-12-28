from __future__ import annotations

import ipaddress
import time
from collections.abc import Callable
from typing import TypeVar

import dns.asyncquery
import dns.asyncresolver
import dns.exception
import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdatatype
import dns.resolver
import httpx
import idna

from domainsmanager_lookup._internal.clients.dns_config import DnsUpstream

_DOH_CONTENT_TYPE = "application/dns-message"
_MIN_RESULT_TTL = 60.0
_MAX_RESULT_TTL = 600.0
_PARENT_NS_CACHE_TTL = 6 * 3600.0
_BOOTSTRAP_IP_CACHE_TTL = 600.0
_EDNS_PAYLOAD_SIZE = 1232

_T = TypeVar("_T")


def _clamped_ttl(ttl: float | None, *, minimum: float, maximum: float) -> float:
    if ttl is None or ttl <= 0:
        return minimum
    return min(max(float(ttl), minimum), maximum)


class DnspythonClient:
    """基于 dnspython 的 RFC 合规 DNSSEC（DS）与父区委派 NS 补全客户端。

    DoH 仅复用 dnspython 的二进制报文编解码并走现有 httpx.AsyncClient，
    避免为 dnspython[doh] 引入 httpx2/httpcore2/h2 第二套 HTTP 栈。
    """

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        upstreams: tuple[DnsUpstream, ...] = (),
        query_timeout: float = 4.0,
        parent_query_timeout: float = 3.0,
        max_parent_servers: int = 2,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._http_client = http_client
        self._owned_http_client: httpx.AsyncClient | None = None
        self._upstreams: tuple[DnsUpstream, ...] = upstreams
        self._query_timeout = query_timeout
        self._parent_query_timeout = parent_query_timeout
        self._max_parent_servers = max_parent_servers
        self._clock = clock or time.monotonic

        self._ds_cache: dict[str, tuple[float, bool]] = {}
        self._ns_cache: dict[str, tuple[float, list[str]]] = {}
        self._parent_ns_cache: dict[str, tuple[float, list[str]]] = {}
        self._bootstrap_cache: dict[str, tuple[float, str]] = {}

    def configure_upstreams(self, upstreams: tuple[DnsUpstream, ...]) -> None:
        if upstreams == self._upstreams:
            return
        self._upstreams = upstreams
        self._ds_cache.clear()
        self._ns_cache.clear()
        self._parent_ns_cache.clear()
        self._bootstrap_cache.clear()

    async def close(self) -> None:
        if self._owned_http_client is not None:
            await self._owned_http_client.aclose()
            self._owned_http_client = None

    async def query_dnssec_delegation(
        self,
        domain,
        *,
        force_refresh: bool = False,
    ) -> bool | None:
        """查询可注册域名的父区 DS 记录（RD=1, CD=1）。

        - NOERROR 且存在 DS 记录 -> True
        - NOERROR 且无 DS 记录（NODATA） -> False
        - NXDOMAIN / SERVFAIL / 超时等 -> None（回退保留 RDAP/WHOIS 解析值，避免 Hold 域名误报）
        """
        qname = domain.registrable_domain
        if not force_refresh:
            cached = self._cache_get(self._ds_cache, qname)
            if cached is not None:
                return cached

        response = await self._query_upstream(qname, "DS", cd=True)
        if response is None or response.rcode() != dns.rcode.NOERROR:
            return None

        target = dns.name.from_text(qname)
        has_ds = False
        ds_ttl: float | None = None
        for rrset in response.answer:
            if rrset.rdtype == dns.rdatatype.DS and rrset.name == target and len(rrset):
                has_ds = True
                ds_ttl = float(rrset.ttl)
                break
        if ds_ttl is None:
            ds_ttl = self._negative_ttl(response)

        ttl = _clamped_ttl(ds_ttl, minimum=_MIN_RESULT_TTL, maximum=_MAX_RESULT_TTL)
        self._cache_set(self._ds_cache, qname, has_ds, ttl)
        return has_ds

    async def query_delegation_nameservers(
        self,
        domain,
        *,
        force_refresh: bool = False,
    ) -> list[str]:
        """向父区权威服务器发送非递归 NS 查询（RD=0），获取与 WHOIS/RDAP 同源的原始委派 NS。"""
        qname = domain.registrable_domain
        if not force_refresh:
            cached = self._cache_get(self._ns_cache, qname)
            if cached is not None:
                return list(cached)

        parent_ips = await self._get_parent_nameserver_ips(
            domain.public_suffix,
            domain.tld,
            force_refresh=force_refresh,
        )
        if not parent_ips:
            return []

        query = dns.message.make_query(
            qname,
            "NS",
            use_edns=0,
            payload=_EDNS_PAYLOAD_SIZE,
        )
        # 显式清除 RD 位，要求父区直接返回委派转介而非递归查询子区。
        query.flags &= ~dns.flags.RD
        target = dns.name.from_text(qname)

        for parent_ip in parent_ips[: self._max_parent_servers]:
            response = await self._query_authoritative_udp_tcp(query, parent_ip)
            if response is None:
                continue
            if response.rcode() != dns.rcode.NOERROR:
                return []
            nameservers, ttl = self._extract_delegation_ns(response, target)
            if nameservers:
                cache_ttl = _clamped_ttl(
                    ttl, minimum=_MIN_RESULT_TTL, maximum=_MAX_RESULT_TTL
                )
                self._cache_set(self._ns_cache, qname, nameservers, cache_ttl)
                return list(nameservers)
            return []
        return []

    async def _query_authoritative_udp_tcp(
        self,
        query: dns.message.QueryMessage,
        parent_ip: str,
    ) -> dns.message.Message | None:
        try:
            return await self._send_udp(
                query, parent_ip, 53, timeout=self._parent_query_timeout
            )
        except dns.message.Truncated:
            try:
                return await self._send_tcp(
                    query, parent_ip, 53, timeout=self._parent_query_timeout
                )
            except (OSError, TimeoutError, dns.exception.DNSException):
                return None
        except (OSError, TimeoutError, dns.exception.DNSException):
            return None

    async def _get_parent_nameserver_ips(
        self,
        public_suffix: str,
        tld: str,
        *,
        force_refresh: bool = False,
    ) -> list[str]:
        if not force_refresh:
            cached = self._cache_get(self._parent_ns_cache, public_suffix)
            if cached is not None:
                return list(cached)

        ns_hosts = await self._query_ns_hosts(public_suffix)
        if not ns_hosts and public_suffix != tld:
            ns_hosts = await self._query_ns_hosts(tld)
        if not ns_hosts:
            return []

        ips: list[str] = []
        seen: set[str] = set()
        for host in ns_hosts[: self._max_parent_servers]:
            resolved = await self._resolve_host_ips(host)
            for ip in resolved:
                if ip not in seen:
                    seen.add(ip)
                    ips.append(ip)
                    if len(ips) >= self._max_parent_servers:
                        break
            if len(ips) >= self._max_parent_servers:
                break

        if ips:
            self._cache_set(
                self._parent_ns_cache, public_suffix, ips, _PARENT_NS_CACHE_TTL
            )
        return ips

    async def _query_ns_hosts(self, zone: str) -> list[str]:
        response = await self._query_upstream(zone, "NS", cd=False)
        if response is None or response.rcode() != dns.rcode.NOERROR:
            return []
        target = dns.name.from_text(zone)
        hosts: set[str] = set()
        for rrset in response.answer:
            if rrset.rdtype == dns.rdatatype.NS and rrset.name == target:
                for rdata in rrset:
                    normalized = self._normalize_hostname(rdata.target.to_text())
                    if normalized:
                        hosts.add(normalized)
        return sorted(hosts)

    async def _resolve_host_ips(self, host: str) -> list[str]:
        target = dns.name.from_text(host)
        for rdtype in ("A", "AAAA"):
            response = await self._query_upstream(host, rdtype, cd=False)
            if response is None or response.rcode() != dns.rcode.NOERROR:
                continue
            expected_type = dns.rdatatype.A if rdtype == "A" else dns.rdatatype.AAAA
            ips: list[str] = []
            for rrset in response.answer:
                if rrset.rdtype == expected_type and rrset.name == target:
                    for rdata in rrset:
                        ips.append(rdata.address)
            if ips:
                return ips
        return []

    async def _query_upstream(
        self,
        qname: str,
        rdtype: str,
        *,
        cd: bool,
    ) -> dns.message.Message | None:
        upstreams = self._upstreams or self._system_nameservers()
        if not upstreams:
            return None

        query = dns.message.make_query(
            qname,
            rdtype,
            use_edns=0,
            payload=_EDNS_PAYLOAD_SIZE,
        )
        query.flags |= dns.flags.RD
        if cd:
            # 对 DS 查询置 CD=1，避免签名损坏的域名在校验型解析器上被 SERVFAIL 掩盖。
            query.flags |= dns.flags.CD

        for upstream in upstreams:
            try:
                response = await self._send_to_upstream(query, upstream)
            except (
                OSError,
                TimeoutError,
                httpx.HTTPError,
                dns.exception.DNSException,
                ValueError,
            ):
                continue
            if response is None:
                continue
            if response.rcode() in {dns.rcode.SERVFAIL, dns.rcode.REFUSED}:
                continue
            return response
        return None

    async def _send_to_upstream(
        self,
        query: dns.message.QueryMessage,
        upstream: DnsUpstream,
    ) -> dns.message.Message | None:
        if upstream.scheme == "udp":
            try:
                return await self._send_udp(
                    query, upstream.host, upstream.port, timeout=self._query_timeout
                )
            except dns.message.Truncated:
                return await self._send_tcp(
                    query, upstream.host, upstream.port, timeout=self._query_timeout
                )
        if upstream.scheme == "tcp":
            return await self._send_tcp(
                query, upstream.host, upstream.port, timeout=self._query_timeout
            )
        if upstream.scheme == "tls":
            where = upstream.host
            if not upstream.is_ip:
                resolved = await self._bootstrap_resolve(upstream.host)
                if not resolved:
                    return None
                where = resolved
            # 无论 host 是 IP 还是域名均传入 server_hostname，以强制启用证书/IP SAN 校验。
            return await self._send_tls(
                query,
                where,
                upstream.port,
                server_hostname=upstream.host,
                timeout=self._query_timeout,
            )
        if upstream.scheme == "https" and upstream.url is not None:
            return await self._send_doh(
                query, upstream.url, timeout=self._query_timeout
            )
        return None

    async def _send_udp(
        self,
        query: dns.message.QueryMessage,
        where: str,
        port: int,
        *,
        timeout: float,
    ) -> dns.message.Message:
        return await dns.asyncquery.udp(
            query,
            where,
            port=port,
            timeout=timeout,
            raise_on_truncation=True,
        )

    async def _send_tcp(
        self,
        query: dns.message.QueryMessage,
        where: str,
        port: int,
        *,
        timeout: float,
    ) -> dns.message.Message:
        return await dns.asyncquery.tcp(
            query,
            where,
            port=port,
            timeout=timeout,
        )

    async def _send_tls(
        self,
        query: dns.message.QueryMessage,
        where: str,
        port: int,
        *,
        server_hostname: str,
        timeout: float,
    ) -> dns.message.Message:
        return await dns.asyncquery.tls(
            query,
            where,
            port=port,
            timeout=timeout,
            server_hostname=server_hostname,
            verify=True,
        )

    async def _send_doh(
        self,
        query: dns.message.QueryMessage,
        url: str,
        *,
        timeout: float,
    ) -> dns.message.Message:
        client = self._get_http_client()
        response = await client.post(
            url,
            content=query.to_wire(),
            headers={
                "Content-Type": _DOH_CONTENT_TYPE,
                "Accept": _DOH_CONTENT_TYPE,
            },
            timeout=timeout,
        )
        response.raise_for_status()
        return dns.message.from_wire(response.content)

    def _system_nameservers(self) -> tuple[DnsUpstream, ...]:
        try:
            resolver = dns.asyncresolver.Resolver(configure=True)
        except (OSError, dns.resolver.NoResolverConfiguration):
            return ()
        entries: list[DnsUpstream] = []
        for raw in resolver.nameservers:
            if not isinstance(raw, str):
                continue
            try:
                ip = str(ipaddress.ip_address(raw))
            except ValueError:
                continue
            port = resolver.nameserver_ports.get(raw, resolver.port)
            entries.append(DnsUpstream(scheme="udp", host=ip, port=port, is_ip=True))
        return tuple(entries)

    async def _bootstrap_resolve(self, hostname: str) -> str | None:
        cached = self._cache_get(self._bootstrap_cache, hostname)
        if cached is not None:
            return cached
        try:
            resolver = dns.asyncresolver.Resolver(configure=True)
            resolver.lifetime = self._query_timeout
            answer = await resolver.resolve(hostname, "A")
        except (OSError, TimeoutError, dns.exception.DNSException):
            return None
        for rdata in answer:
            ip = rdata.address
            ttl = _clamped_ttl(
                float(answer.rrset.ttl) if answer.rrset is not None else None,
                minimum=_MIN_RESULT_TTL,
                maximum=_BOOTSTRAP_IP_CACHE_TTL,
            )
            self._cache_set(self._bootstrap_cache, hostname, ip, ttl)
            return ip
        return None

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        if self._owned_http_client is None:
            self._owned_http_client = httpx.AsyncClient()
        return self._owned_http_client

    @classmethod
    def _extract_delegation_ns(
        cls,
        response: dns.message.Message,
        target: dns.name.Name,
    ) -> tuple[list[str], float | None]:
        # AA=1 表示父子同区（如 nic.de），读 Answer；AA=0 为标准委派转介，读 Authority。
        section = (
            response.answer if response.flags & dns.flags.AA else response.authority
        )
        nameservers: set[str] = set()
        ttl: float | None = None
        for rrset in section:
            # 严格限定 owner == target，忽略上级后缀的中间层转介避免误标委派 NS。
            if rrset.rdtype == dns.rdatatype.NS and rrset.name == target:
                ttl = float(rrset.ttl) if ttl is None else min(ttl, float(rrset.ttl))
                for rdata in rrset:
                    normalized = cls._normalize_hostname(rdata.target.to_text())
                    if normalized:
                        nameservers.add(normalized)
        return sorted(nameservers), ttl

    @staticmethod
    def _negative_ttl(response: dns.message.Message) -> float | None:
        for rrset in response.authority:
            if rrset.rdtype == dns.rdatatype.SOA and len(rrset):
                return float(min(rrset.ttl, rrset[0].minimum))
        return None

    @staticmethod
    def _normalize_hostname(raw: str) -> str | None:
        candidate = raw.strip().rstrip(".")
        if not candidate:
            return None
        try:
            return idna.encode(candidate, uts46=True).decode("ascii").casefold()
        except idna.IDNAError:
            return None

    def _cache_get(self, cache: dict[str, tuple[float, _T]], key: str) -> _T | None:
        entry = cache.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= self._clock():
            cache.pop(key, None)
            return None
        return value

    def _cache_set(
        self,
        cache: dict[str, tuple[float, _T]],
        key: str,
        value: _T,
        ttl: float,
    ) -> None:
        cache[key] = (self._clock() + ttl, value)
