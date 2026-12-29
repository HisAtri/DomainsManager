"""Webhook 直连出站目标 IP 过滤与传输层封装。

设计约束：
- 仅在直连模式（未配置 webhook_proxy_url）下启用本模块，防止 SSRF 与 DNS Rebinding；
- 代理模式下本地不做 DNS 解析也不做 IP 拦截，避免泄露服务器出口 IP 或制造不一致的伪安全逻辑；
- 通过自定义 httpcore.AsyncNetworkBackend 在 TCP 握手前解析并固定放行的目标 IP，
  既兼容系统 DNS 与 /etc/hosts（如容器名互访），又能原生保留 TLS SNI、证书校验与 Host 头。
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import httpcore
import httpx

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

MAX_WEBHOOK_CIDR_ENTRIES = 256

# IANA IPv4 / IPv6 Special-Purpose Address Registries 中 Globally Reachable = False 的 33 条 CIDR
# （依据 RFC 6890 / RFC 8190 及后续更新），作为 Webhook 直连默认黑名单。
DEFAULT_WEBHOOK_BLOCKED_CIDRS: tuple[str, ...] = (
    # IPv4 (19)
    "0.0.0.0/8",  # RFC 791: This network
    "0.0.0.0/32",  # RFC 1122: This host on this network
    "10.0.0.0/8",  # RFC 1918: Private-Use
    "100.64.0.0/10",  # RFC 6598: Shared Address Space (CGNAT)
    "127.0.0.0/8",  # RFC 1122: Loopback
    "169.254.0.0/16",  # RFC 3927: Link Local / Cloud Metadata
    "172.16.0.0/12",  # RFC 1918: Private-Use
    "192.0.0.0/24",  # RFC 6890: IETF Protocol Assignments
    "192.0.0.0/29",  # RFC 7335: IPv4 Service Continuity Prefix
    "192.0.0.8/32",  # RFC 7600: IPv4 dummy address
    "192.0.0.170/32",  # RFC 7050: NAT64/DNS64 Discovery
    "192.0.0.171/32",  # RFC 7050: NAT64/DNS64 Discovery
    "192.0.2.0/24",  # RFC 5737: Documentation (TEST-NET-1)
    "192.168.0.0/16",  # RFC 1918: Private-Use
    "198.18.0.0/15",  # RFC 2544: Benchmarking
    "198.51.100.0/24",  # RFC 5737: Documentation (TEST-NET-2)
    "203.0.113.0/24",  # RFC 5737: Documentation (TEST-NET-3)
    "240.0.0.0/4",  # RFC 1112: Reserved
    "255.255.255.255/32",  # RFC 8190: Limited Broadcast
    # IPv6 (14)
    "::1/128",  # RFC 4291: Loopback Address
    "::/128",  # RFC 4291: Unspecified Address
    "::ffff:0:0/96",  # RFC 4291: IPv4-mapped Address
    "64:ff9b:1::/48",  # RFC 8215: IPv4-IPv6 Translat. Local-Use
    "100::/64",  # RFC 6666: Discard-Only Address Block
    "2001::/23",  # RFC 2928: IETF Protocol Assignments
    "2001:2::/48",  # RFC 5180: Benchmarking
    "2001:10::/28",  # RFC 4843: Deprecated ORCHID
    "2001:db8::/32",  # RFC 3849: Documentation
    "2002::/16",  # RFC 3056: 6to4
    "3fff::/20",  # RFC 9637: Documentation
    "5f00::/16",  # RFC 9602: Segment Routing (SRv6) SIDs
    "fc00::/7",  # RFC 4193: Unique-Local
    "fe80::/10",  # RFC 4291: Link-Local Unicast
)

DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT: str = "\n".join(DEFAULT_WEBHOOK_BLOCKED_CIDRS)


class WebhookDestinationBlockedError(Exception):
    """目标 IP 命中 Webhook 出站黑名单策略且未被白名单放行。"""


def parse_webhook_cidrs(
    raw: str | None,
    *,
    field_name: str = "CIDR",
    max_entries: int = MAX_WEBHOOK_CIDR_ENTRIES,
) -> tuple[IPNetwork, ...]:
    """解析多行 CIDR 文本，忽略空行与 `#` 注释行并去重。"""
    if raw is None or not raw.strip():
        return ()

    networks: list[IPNetwork] = []
    seen: set[IPNetwork] = set()
    for raw_line in raw.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if len(networks) >= max_entries:
            raise ValueError(f"{field_name} 最多允许配置 {max_entries} 条网段")
        try:
            network = ipaddress.ip_network(line, strict=False)
        except ValueError as exc:
            raise ValueError(f"{field_name} 包含无效的 IP 或 CIDR：{line!r}") from exc
        if network not in seen:
            seen.add(network)
            networks.append(network)
    return tuple(networks)


@dataclass(frozen=True, slots=True)
class WebhookEgressPolicy:
    """Webhook 直连目标 IP 过滤策略：白名单优先于黑名单。"""

    blocked: tuple[IPNetwork, ...]
    allowed: tuple[IPNetwork, ...]

    @classmethod
    def from_raw(
        cls,
        *,
        blocked_cidrs: str | None,
        allowed_cidrs: str | None,
    ) -> WebhookEgressPolicy:
        return cls(
            blocked=parse_webhook_cidrs(
                blocked_cidrs, field_name="webhook_blocked_cidrs"
            ),
            allowed=parse_webhook_cidrs(
                allowed_cidrs, field_name="webhook_allowed_cidrs"
            ),
        )

    def is_ip_allowed(self, ip: IPAddress) -> bool:
        # 将 IPv4-mapped IPv6（如 ::ffff:127.0.0.1）解包为 IPv4 再判定，
        # 避免管理员编辑 IPv6 黑名单后仍被映射地址绕过 IPv4 规则。
        target: IPAddress = (
            ip.ipv4_mapped
            if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None
            else ip
        )
        if any(target in net for net in self.allowed if net.version == target.version):
            return True
        return not any(
            target in net for net in self.blocked if net.version == target.version
        )


class FilteredAsyncNetworkBackend(httpcore.AsyncNetworkBackend):
    """在 TCP 建连前解析并过滤目标 IP，仅连接策略放行的具体 IP。"""

    def __init__(
        self,
        policy: WebhookEgressPolicy,
        inner: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._policy = policy
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        candidates = await self._resolve_allowed_ips(host, port)
        last_error: Exception | None = None
        for ip_text in candidates:
            try:
                return await self._inner.connect_tcp(
                    ip_text,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (OSError, httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        assert last_error is not None
        raise last_error

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return await self._inner.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)

    async def _resolve_allowed_ips(self, host: str, port: int) -> list[str]:
        # 去掉 IPv6 字面量可能带有的方括号。
        normalized = host.strip("[]")
        try:
            literal_ip = ipaddress.ip_address(normalized)
        except ValueError:
            literal_ip = None

        if literal_ip is not None:
            if not self._policy.is_ip_allowed(literal_ip):
                raise WebhookDestinationBlockedError(
                    "Webhook destination is blocked by policy"
                )
            return [str(literal_ip)]

        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(normalized, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise httpcore.ConnectError(str(exc)) from exc

        seen: set[str] = set()
        allowed_ips: list[str] = []
        resolved_any = False
        for _family, _socktype, _proto, _canonname, sockaddr in infos:
            raw_ip = sockaddr[0]
            try:
                parsed = ipaddress.ip_address(raw_ip)
            except ValueError:
                continue
            resolved_any = True
            ip_text = str(parsed)
            if ip_text in seen:
                continue
            seen.add(ip_text)
            if self._policy.is_ip_allowed(parsed):
                allowed_ips.append(ip_text)

        if not resolved_any:
            raise httpcore.ConnectError("Webhook destination resolved to no addresses")
        if not allowed_ips:
            raise WebhookDestinationBlockedError(
                "Webhook destination is blocked by policy"
            )
        return allowed_ips


class WebhookDirectTransport(httpx.AsyncHTTPTransport):
    """复用 httpx.AsyncHTTPTransport 的响应与异常映射，仅注入过滤后端。"""

    def __init__(
        self,
        policy: WebhookEgressPolicy,
        *,
        network_backend: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        super().__init__(verify=True, trust_env=False)
        ssl_context = getattr(self._pool, "_ssl_context", None)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            network_backend=FilteredAsyncNetworkBackend(policy, inner=network_backend),
        )
