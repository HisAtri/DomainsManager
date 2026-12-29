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

import anyio
import httpcore
import httpx

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

MAX_WEBHOOK_CIDR_ENTRIES = 256
# RFC 8305 (Happy Eyeballs v2) 推荐的默认连接尝试间隔（250ms）。
DEFAULT_HAPPY_EYEBALLS_DELAY_SECONDS = 0.25
# 限制单次建连最多尝试的放行 IP 数量，防止恶意域名返回大量 A/AAAA 记录造成并发连接风暴。
MAX_WEBHOOK_CONNECT_CANDIDATES = 10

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


def _interleave_address_families(ips: list[IPAddress]) -> list[str]:
    """按 RFC 8305 第 4 节交错排布双栈地址族，避免单一故障地址族垄断靠前的尝试位次。"""
    if len(ips) <= 1:
        return [str(ip) for ip in ips]
    first_version = ips[0].version
    primary = [ip for ip in ips if ip.version == first_version]
    secondary = [ip for ip in ips if ip.version != first_version]
    interleaved: list[str] = []
    for idx in range(max(len(primary), len(secondary))):
        if idx < len(primary):
            interleaved.append(str(primary[idx]))
        if idx < len(secondary):
            interleaved.append(str(secondary[idx]))
    return interleaved


class FilteredAsyncNetworkBackend(httpcore.AsyncNetworkBackend):
    """在 TCP 建连前解析并过滤目标 IP，仅连接策略放行的具体 IP。"""

    def __init__(
        self,
        policy: WebhookEgressPolicy,
        inner: httpcore.AsyncNetworkBackend | None = None,
        *,
        happy_eyeballs_delay: float = DEFAULT_HAPPY_EYEBALLS_DELAY_SECONDS,
        max_candidates: int = MAX_WEBHOOK_CONNECT_CANDIDATES,
    ) -> None:
        self._policy = policy
        self._inner = inner or httpcore.AnyIOBackend()
        self._happy_eyeballs_delay = happy_eyeballs_delay
        self._max_candidates = max_candidates

    @staticmethod
    def _remaining_timeout(
        deadline: float | None, loop: asyncio.AbstractEventLoop
    ) -> float | None:
        if deadline is None:
            return None
        return max(0.0, deadline - loop.time())

    @staticmethod
    async def _close_streams(streams: list[httpcore.AsyncNetworkStream]) -> None:
        """在屏蔽取消信号的上下文中逐一关闭待回收连接，避免取消检查点打断后续流的释放。"""
        cancelled = False
        while streams:
            stream = streams.pop()
            aclose = getattr(stream, "aclose", None)
            if not callable(aclose):
                continue
            close_task = asyncio.create_task(aclose())
            while True:
                try:
                    with anyio.CancelScope(shield=True):
                        await asyncio.shield(close_task)
                    break
                except asyncio.CancelledError:
                    cancelled = True
                except (OSError, httpcore.NetworkError):
                    break
        if cancelled:
            raise asyncio.CancelledError

    @staticmethod
    async def _cancel_and_drain_tasks(tasks: list[asyncio.Task[Any]]) -> None:
        """取消全部未完成子任务并等待其收尾，即使清理期间收到外部取消也不提前放弃收尾。"""
        pending = [task for task in tasks if not task.done()]
        for task in pending:
            task.cancel()
        if not pending:
            return
        drain_task = asyncio.gather(*pending, return_exceptions=True)
        cancelled = False
        while True:
            try:
                with anyio.CancelScope(shield=True):
                    await asyncio.shield(drain_task)
                break
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        loop = asyncio.get_running_loop()
        normalized_socket_options = (
            tuple(socket_options) if socket_options is not None else None
        )
        tasks: list[asyncio.Task[None]] = []
        helper_tasks: list[asyncio.Task[Any]] = []
        connected_stream: httpcore.AsyncNetworkStream | None = None
        extra_streams: list[httpcore.AsyncNetworkStream] = []
        errors: list[Exception] = []
        winner_event = asyncio.Event()
        handoff_complete = False

        try:
            try:
                # 将 DNS 解析与全部候选 IP 的建连统一纳入单次总超时预算，
                # 防止多条不可达 IP 将建连耗时放大 N 倍或因慢 DNS 突破总超时。
                async with asyncio.timeout(timeout) as timeout_cm:
                    deadline = timeout_cm.when()
                    candidates = await self._resolve_allowed_ips(host, port)

                    if len(candidates) == 1:
                        remaining = self._remaining_timeout(deadline, loop)
                        if remaining is not None and remaining <= 0:
                            raise httpcore.ConnectTimeout(
                                "Webhook connection timed out"
                            )
                        connected_stream = await self._inner.connect_tcp(
                            candidates[0],
                            port,
                            timeout=remaining,
                            local_address=local_address,
                            socket_options=normalized_socket_options,
                        )
                    else:

                        async def _attempt(
                            ip_text: str, attempt_done: asyncio.Event
                        ) -> None:
                            nonlocal connected_stream
                            try:
                                remaining = self._remaining_timeout(deadline, loop)
                                if remaining is not None and remaining <= 0:
                                    errors.append(
                                        httpcore.ConnectTimeout(
                                            "Webhook connection timed out"
                                        )
                                    )
                                    return
                                stream = await self._inner.connect_tcp(
                                    ip_text,
                                    port,
                                    timeout=remaining,
                                    local_address=local_address,
                                    socket_options=normalized_socket_options,
                                )
                            except (
                                OSError,
                                httpcore.ConnectError,
                                httpcore.ConnectTimeout,
                            ) as exc:
                                errors.append(exc)
                                return
                            finally:
                                attempt_done.set()

                            # 建连返回后不在此处 await 关闭，而是同步归集多余连接，
                            # 避免主协程 cancel 子任务时打断多余流的 aclose()。
                            if connected_stream is None:
                                connected_stream = stream
                                winner_event.set()
                            else:
                                extra_streams.append(stream)

                        # 按 RFC 8305 (Happy Eyeballs) 错峰并发建连：
                        # 既保证首 IP 黑洞（如无 IPv6 出口静默丢包）时能在 250ms 后快速回退到下一个 IP，
                        # 又能在前一个尝试快速失败（如 ECONNREFUSED）时立即推进而无需空等。
                        winner_wait_task = asyncio.create_task(winner_event.wait())
                        helper_tasks.append(winner_wait_task)
                        for idx, ip_text in enumerate(candidates):
                            if winner_event.is_set():
                                break
                            attempt_done = asyncio.Event()
                            tasks.append(
                                asyncio.create_task(_attempt(ip_text, attempt_done))
                            )
                            if idx < len(candidates) - 1:
                                done_wait_task = asyncio.create_task(
                                    attempt_done.wait()
                                )
                                helper_tasks.append(done_wait_task)
                                try:
                                    await asyncio.wait(
                                        (winner_wait_task, done_wait_task),
                                        timeout=self._happy_eyeballs_delay,
                                        return_when=asyncio.FIRST_COMPLETED,
                                    )
                                finally:
                                    if not done_wait_task.done():
                                        done_wait_task.cancel()
                                if winner_event.is_set():
                                    break

                        pending_waiters: set[asyncio.Task[Any]] = {
                            *(task for task in tasks if not task.done()),
                            winner_wait_task,
                        }
                        while not winner_event.is_set() and len(pending_waiters) > 1:
                            _done, pending_waiters = await asyncio.wait(
                                pending_waiters,
                                return_when=asyncio.FIRST_COMPLETED,
                            )
            except TimeoutError as exc:
                raise httpcore.ConnectTimeout("Webhook connection timed out") from exc
            finally:
                # 先取消并等待所有子任务及辅助等待任务退出，确保竞态下刚建成的连接都已归集。
                await self._cancel_and_drain_tasks([*tasks, *helper_tasks])
                # 无论成功还是失败，所有非获胜的多余连接都必须回收。
                if extra_streams:
                    await self._close_streams(extra_streams)

            if connected_stream is not None:
                # 仅在所有子任务和多余连接都清理完毕、且后续不再有任何 await 点时交接获胜连接，
                # 避免清理阶段被外部取消时泄漏 connected_stream。
                handoff_complete = True
                return connected_stream
        finally:
            if not handoff_complete:
                to_close: list[httpcore.AsyncNetworkStream] = [*extra_streams]
                extra_streams.clear()
                if connected_stream is not None:
                    to_close.append(connected_stream)
                    connected_stream = None
                if to_close:
                    await self._close_streams(to_close)

        for task in tasks:
            if not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    raise exc
        assert errors
        raise errors[-1]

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
        allowed_ips: list[IPAddress] = []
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
                allowed_ips.append(parsed)

        if not resolved_any:
            raise httpcore.ConnectError("Webhook destination resolved to no addresses")
        if not allowed_ips:
            raise WebhookDestinationBlockedError(
                "Webhook destination is blocked by policy"
            )
        # 先双栈交错再截断，确保大量 AAAA 记录不会挤掉可用的 IPv4 候选。
        return _interleave_address_families(allowed_ips)[: self._max_candidates]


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
