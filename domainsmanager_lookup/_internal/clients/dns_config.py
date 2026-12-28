from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

import idna

DnsScheme = Literal["udp", "tcp", "tls", "https"]

MAX_DNS_UPSTREAMS = 10
_ALLOWED_SCHEMES: frozenset[str] = frozenset({"udp", "tcp", "tls", "https"})
_DEFAULT_PORTS: dict[DnsScheme, int] = {
    "udp": 53,
    "tcp": 53,
    "tls": 853,
    "https": 443,
}


@dataclass(frozen=True, slots=True)
class DnsUpstream:
    """标准化后的上游 DNS 配置条目。"""

    scheme: DnsScheme
    host: str
    port: int
    url: str | None = None
    is_ip: bool = False


def parse_dns_upstreams(
    raw: str | None,
    *,
    max_entries: int = MAX_DNS_UPSTREAMS,
) -> tuple[DnsUpstream, ...]:
    """解析多行 DNS 上游 URI 文本（支持 udp/tcp/tls/https），留空返回空元组。"""
    if raw is None or not raw.strip():
        return ()

    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(lines) > max_entries:
        raise ValueError(f"DNS 上游地址最多允许配置 {max_entries} 个")

    result: list[DnsUpstream] = []
    seen: set[DnsUpstream] = set()
    for line in lines:
        upstream = _parse_single_upstream(line)
        if upstream not in seen:
            seen.add(upstream)
            result.append(upstream)
    return tuple(result)


def _parse_single_upstream(entry: str) -> DnsUpstream:
    if any(ch.isspace() or ord(ch) < 32 for ch in entry):
        raise ValueError(f"DNS 上游地址不能包含空白或控制字符：{entry!r}")

    parsed = urlsplit(entry)
    scheme = parsed.scheme.casefold()
    # 强制显式带 scheme，避免 urlsplit("1.1.1.1:53") 把 IP 误解析为 scheme。
    if scheme not in _ALLOWED_SCHEMES:
        raise ValueError(
            f"DNS 上游地址必须以 udp://、tcp://、tls:// 或 https:// 开头：{entry!r}"
        )
    typed_scheme: DnsScheme = scheme  # type: ignore[assignment]

    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"DNS 上游地址不能包含用户名或密码：{entry!r}")
    if parsed.fragment:
        raise ValueError(f"DNS 上游地址不能包含 fragment（#）：{entry!r}")

    raw_host = parsed.hostname
    if not raw_host:
        raise ValueError(f"DNS 上游地址缺少主机：{entry!r}")

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise ValueError(f"DNS 上游地址端口无效：{entry!r}") from exc

    if explicit_port is None:
        port = _DEFAULT_PORTS[typed_scheme]
    elif 1 <= explicit_port <= 65535:
        port = explicit_port
    else:
        raise ValueError(f"DNS 上游地址端口必须在 1～65535 之间：{entry!r}")

    host, is_ip = _normalize_host(raw_host, typed_scheme, entry)

    if typed_scheme in {"udp", "tcp"}:
        # 避免 UDP/TCP 上游本身依赖系统 DNS 引导解析造成循环依赖。
        if not is_ip:
            raise ValueError(f"{typed_scheme}:// 上游仅支持 IPv4/IPv6 地址：{entry!r}")
        if parsed.path or parsed.query:
            raise ValueError(f"{typed_scheme}:// 上游不能包含路径或查询参数：{entry!r}")
        return DnsUpstream(scheme=typed_scheme, host=host, port=port, is_ip=True)

    if typed_scheme == "tls":
        if parsed.path or parsed.query:
            raise ValueError(f"tls:// 上游不能包含路径或查询参数：{entry!r}")
        return DnsUpstream(scheme="tls", host=host, port=port, is_ip=is_ip)

    path = parsed.path or "/dns-query"
    formatted_host = f"[{host}]" if ":" in host else host
    netloc = (
        formatted_host
        if port == _DEFAULT_PORTS["https"]
        else f"{formatted_host}:{port}"
    )
    canonical_url = urlunsplit(("https", netloc, path, parsed.query, ""))
    return DnsUpstream(
        scheme="https",
        host=host,
        port=port,
        url=canonical_url,
        is_ip=is_ip,
    )


def _normalize_host(raw_host: str, scheme: DnsScheme, entry: str) -> tuple[str, bool]:
    try:
        return str(ipaddress.ip_address(raw_host)), True
    except ValueError:
        pass

    candidate = raw_host.rstrip(".")
    if not candidate:
        raise ValueError(f"DNS 上游地址主机无效：{entry!r}")
    if scheme in {"udp", "tcp"}:
        return candidate.casefold(), False

    try:
        ascii_host = idna.encode(candidate, uts46=True).decode("ascii").casefold()
    except idna.IDNAError as exc:
        raise ValueError(f"DNS 上游地址域名无效：{entry!r}") from exc
    return ascii_host, False
