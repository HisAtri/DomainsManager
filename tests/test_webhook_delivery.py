from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Any, ClassVar
from uuid import uuid4

import pytest
from pydantic import ValidationError

from domainsmanager_api import notifier
from domainsmanager_api.runtime_policies import RuntimePolicies
from domainsmanager_api.schemas.notifications import CreateNotificationRuleRequest
from domainsmanager_api.webhook_egress import (
    DEFAULT_WEBHOOK_BLOCKED_CIDRS,
    DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT,
    FilteredAsyncNetworkBackend,
    WebhookDestinationBlockedError,
    WebhookDirectTransport,
    WebhookEgressPolicy,
    parse_webhook_cidrs,
)
from domainsmanager_application.notifications import (
    NotificationDeliveryFailure,
    OutboxMessage,
)


class FakeResponseContext(AbstractAsyncContextManager):
    def __init__(self, status_code: int, headers: dict[str, str]) -> None:
        self.response = type(
            "HeaderOnlyResponse",
            (),
            {"status_code": status_code, "headers": headers},
        )()

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *_args: object) -> None:
        return None


class FakeClient(AbstractAsyncContextManager):
    status_code = 204
    response_headers: ClassVar[dict[str, str]] = {}
    init_kwargs: ClassVar[dict[str, Any]] = {}
    request: tuple[str, str, dict, dict] | None = None

    def __init__(self, **kwargs: Any) -> None:
        type(self).init_kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    def stream(self, method: str, url: str, *, json: dict, headers: dict):
        type(self).request = method, url, json, headers
        return FakeResponseContext(self.status_code, self.response_headers)


def message() -> OutboxMessage:
    return OutboxMessage(
        id=uuid4(),
        lease_token=uuid4(),
        channel="webhook",
        channel_config={"webhook_url": "https://hooks.example.test/events"},
        payload={"id": str(uuid4()), "type": "domain.status_changed", "data": {}},
        attempt_count=1,
        recipient_email=None,
    )


@pytest.mark.asyncio
async def test_webhook_streams_headers_only_and_uses_only_admin_proxy(
    monkeypatch,
) -> None:
    policies = RuntimePolicies(
        webhook_proxy_url="socks5://proxy.example.test:1080",
    )

    async def effective(*_args: object) -> RuntimePolicies:
        return policies

    monkeypatch.setattr(notifier, "delivery_settings", effective)
    monkeypatch.setattr(notifier.httpx, "AsyncClient", FakeClient)
    FakeClient.status_code = 204
    FakeClient.response_headers = {"Content-Encoding": "gzip"}

    result = await notifier.deliver(message(), object())

    assert result.outcome == "success"
    assert result.response_status_code == 204
    assert FakeClient.init_kwargs["proxy"] == "socks5://proxy.example.test:1080"
    assert FakeClient.init_kwargs["trust_env"] is False
    assert FakeClient.init_kwargs["verify"] is True
    assert FakeClient.init_kwargs["follow_redirects"] is False
    assert FakeClient.request is not None
    assert FakeClient.request[0] == "POST"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "outcome", "retryable", "message_text"),
    [
        (301, "redirect_rejected", False, "redirect"),
        (302, "redirect_rejected", False, "redirect"),
        (303, "redirect_rejected", False, "redirect"),
        (307, "redirect_rejected", False, "redirect"),
        (308, "redirect_rejected", False, "redirect"),
        (429, "rate_limited", True, "rate limited"),
        (404, "http_error", False, "4**"),
        (503, "http_error", True, "5**"),
    ],
)
async def test_webhook_statuses_are_classified_and_sanitized(
    monkeypatch, status: int, outcome: str, retryable: bool, message_text: str
) -> None:
    policies = RuntimePolicies()

    async def effective(*_args: object) -> RuntimePolicies:
        return policies

    monkeypatch.setattr(notifier, "delivery_settings", effective)
    monkeypatch.setattr(notifier.httpx, "AsyncClient", FakeClient)
    FakeClient.status_code = status
    FakeClient.response_headers = {"Retry-After": "120"}

    with pytest.raises(NotificationDeliveryFailure) as raised:
        await notifier.deliver(message(), object())

    assert raised.value.outcome == outcome
    assert raised.value.retryable is retryable
    assert raised.value.response_status_code == status
    assert message_text in str(raised.value)
    assert "hooks.example" not in str(raised.value)
    if status == 429:
        assert raised.value.retry_after is not None
        assert raised.value.retry_after.total_seconds() == 120


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.test/events",
        "https://hooks.example.test:8443/events",
        "https://user:pass@hooks.example.test/events",
        "https://hooks.example.test/events#fragment",
    ],
)
def test_webhook_rule_rejects_unsafe_endpoint_urls(url: str) -> None:
    with pytest.raises(ValidationError):
        CreateNotificationRuleRequest.model_validate(
            {
                "event_type": "domain.status_changed",
                "channel": "webhook",
                "webhook_name": "Alerts",
                "webhook_url": url,
            }
        )


@pytest.mark.parametrize("encryption", ["starttls", "ssl_tls"])
def test_smtp_unwraps_secret_password_and_verifies_tls_certificates(
    monkeypatch: pytest.MonkeyPatch, encryption: str
) -> None:
    import ssl

    captured: dict[str, Any] = {}

    class FakeSmtp:
        def __init__(self, host: str, port: int, *, timeout: float, context=None):
            captured["host"] = host
            captured["port"] = port
            captured["timeout"] = timeout
            captured["init_context"] = context

        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self, *, context=None) -> None:
            captured["starttls_context"] = context

        def login(self, username: str, password: str) -> None:
            captured["login"] = (username, password)

        def send_message(self, email) -> None:
            captured["subject"] = email["Subject"]

    monkeypatch.setattr(notifier.smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(notifier.smtplib, "SMTP_SSL", FakeSmtp)

    from pydantic import SecretStr

    policies = RuntimePolicies(
        smtp_enabled=True,
        smtp_host="smtp.example.test",
        smtp_port=465 if encryption == "ssl_tls" else 587,
        smtp_encryption=encryption,
        smtp_from="noreply@example.test",
        smtp_username="mailer",
        smtp_password=SecretStr("plain-secret-value"),
    )
    notifier._send_rendered_email(
        "user@example.test", "Test Subject", "plain body", "<p>html</p>", policies
    )

    assert captured["login"] == ("mailer", "plain-secret-value")
    assert captured["subject"] == "Test Subject"
    tls_context = (
        captured["init_context"]
        if encryption == "ssl_tls"
        else captured["starttls_context"]
    )
    assert isinstance(tls_context, ssl.SSLContext)
    assert tls_context.verify_mode == ssl.CERT_REQUIRED
    assert tls_context.check_hostname is True


@pytest.mark.asyncio
async def test_legacy_smtp_starttls_does_not_override_explicit_smtp_encryption(
    tmp_path,
) -> None:
    from datetime import UTC, datetime

    from domainsmanager_persistence.db import (
        create_engine,
        create_session_factory,
        run_migrations,
    )
    from domainsmanager_persistence.models import GlobalSetting
    from tests.database import sqlite_database

    db = sqlite_database(tmp_path / "smtp-legacy.db")
    await run_migrations(db)
    engine = create_engine(db)
    sessions = create_session_factory(engine)
    now = datetime(2026, 12, 28, tzinfo=UTC)
    try:
        async with sessions.begin() as session:
            session.add_all(
                [
                    GlobalSetting(
                        key="smtp_encryption",
                        value="ssl_tls",
                        version=1,
                        updated_at=now,
                    ),
                    GlobalSetting(
                        key="smtp_starttls",
                        value="true",
                        version=1,
                        updated_at=now,
                    ),
                ]
            )
        effective = await notifier.delivery_settings(sessions)
        assert effective.smtp_encryption == "ssl_tls"
    finally:
        await engine.dispose()


def test_default_webhook_blocked_cidrs_has_33_rfc_entries() -> None:
    assert len(DEFAULT_WEBHOOK_BLOCKED_CIDRS) == 33
    parsed = parse_webhook_cidrs(DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT)
    assert len(parsed) == 33


def test_webhook_egress_policy_default_blacklist_and_allowlist_override() -> None:
    import ipaddress

    policy = WebhookEgressPolicy.from_raw(
        blocked_cidrs=DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT,
        allowed_cidrs="172.18.0.0/16 # Docker bridge\n10.0.1.50",
    )

    for blocked in (
        "127.0.0.1",
        "10.0.0.1",
        "100.64.0.1",
        "169.254.169.254",
        "172.19.0.1",
        "192.168.1.10",
        "::1",
        "fc00::1",
        "fe80::1",
        "2001:db8::1",
        "::ffff:127.0.0.1",
    ):
        assert not policy.is_ip_allowed(ipaddress.ip_address(blocked)), blocked

    for allowed in (
        "93.184.216.34",
        "2606:2800:220:1:248:1893:25c8:1946",
        "172.18.0.9",
        "10.0.1.50",
    ):
        assert policy.is_ip_allowed(ipaddress.ip_address(allowed)), allowed

    # 即使黑名单移除了 IPv6 ::ffff:0:0/96，IPv4-mapped IPv6 仍应受 IPv4 黑名单约束。
    ipv4_only_policy = WebhookEgressPolicy.from_raw(
        blocked_cidrs="127.0.0.0/8\n10.0.0.0/8",
        allowed_cidrs="",
    )
    assert not ipv4_only_policy.is_ip_allowed(ipaddress.ip_address("::ffff:127.0.0.1"))

    # 管理员清空黑名单时全部放行。
    open_policy = WebhookEgressPolicy.from_raw(blocked_cidrs="", allowed_cidrs="")
    assert open_policy.is_ip_allowed(ipaddress.ip_address("127.0.0.1"))


def test_runtime_policies_validate_webhook_cidrs_and_proxy_schemes() -> None:
    for proxy_url in (
        "http://127.0.0.1:8080",
        "https://proxy.example.test:8443",
        "socks5://127.0.0.1:1080",
        "socks5h://proxy.example.test:1080",
    ):
        assert (
            RuntimePolicies(webhook_proxy_url=proxy_url).webhook_proxy_url == proxy_url
        )

    with pytest.raises(ValidationError):
        RuntimePolicies(webhook_blocked_cidrs="not-a-cidr")
    with pytest.raises(ValidationError):
        RuntimePolicies(webhook_allowed_cidrs="999.0.0.1/24")


@pytest.mark.asyncio
async def test_filtered_network_backend_blocks_private_and_connects_only_allowed_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import socket

    import httpcore

    connected: list[tuple[str, int]] = []

    class RecordingBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            connected.append((host, port))
            return object()

    policy = WebhookEgressPolicy.from_raw(
        blocked_cidrs=DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT,
        allowed_cidrs="172.18.0.0/16",
    )
    backend = FilteredAsyncNetworkBackend(policy, inner=RecordingBackend())

    # 1. IP 字面量命中黑名单时，在建连前直接拦截。
    with pytest.raises(WebhookDestinationBlockedError):
        await backend.connect_tcp("127.0.0.1", 443)
    assert connected == []

    # 2. 多条 A/AAAA 解析记录时，跳过被拦截 IP，仅向放行 IP 发起连接。
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(host: str, port: int, **_kwargs: Any):
        if host == "mixed.example.test":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            ]
        if host == "all-blocked.example.test":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port)),
            ]
        if host == "alert-bot":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.18.0.9", port)),
            ]
        return []

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)

    await backend.connect_tcp("mixed.example.test", 443)
    assert connected == [("93.184.216.34", 443)]

    with pytest.raises(WebhookDestinationBlockedError):
        await backend.connect_tcp("all-blocked.example.test", 443)
    assert connected == [("93.184.216.34", 443)]

    # 3. 容器名经本地 DNS 解析到白名单网段时正常放行。
    await backend.connect_tcp("alert-bot", 443)
    assert connected == [("93.184.216.34", 443), ("172.18.0.9", 443)]


@pytest.mark.asyncio
async def test_webhook_direct_uses_filtered_transport_and_maps_blocked_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policies = RuntimePolicies()

    async def effective(*_args: object) -> RuntimePolicies:
        return policies

    class BlockedClient(FakeClient):
        def stream(self, method: str, url: str, *, json: dict, headers: dict):
            raise WebhookDestinationBlockedError(
                "Webhook destination is blocked by policy"
            )

    monkeypatch.setattr(notifier, "delivery_settings", effective)
    monkeypatch.setattr(notifier.httpx, "AsyncClient", BlockedClient)

    with pytest.raises(NotificationDeliveryFailure) as raised:
        await notifier.deliver(message(), object())

    assert "proxy" not in BlockedClient.init_kwargs
    assert isinstance(BlockedClient.init_kwargs["transport"], WebhookDirectTransport)
    assert raised.value.outcome == "blocked_destination"
    assert raised.value.retryable is False
    assert "blocked" in str(raised.value)


@pytest.mark.asyncio
async def test_webhook_proxy_skips_direct_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policies = RuntimePolicies(webhook_proxy_url="socks5h://proxy.example.test:1080")

    async def effective(*_args: object) -> RuntimePolicies:
        return policies

    monkeypatch.setattr(notifier, "delivery_settings", effective)
    monkeypatch.setattr(notifier.httpx, "AsyncClient", FakeClient)
    FakeClient.status_code = 200

    result = await notifier.deliver(message(), object())

    assert result.outcome == "success"
    assert FakeClient.init_kwargs["proxy"] == "socks5h://proxy.example.test:1080"
    assert "transport" not in FakeClient.init_kwargs


@pytest.mark.asyncio
async def test_delivery_settings_preserves_empty_webhook_blocked_cidrs(
    tmp_path,
) -> None:
    from datetime import UTC, datetime

    from domainsmanager_persistence.db import (
        create_engine,
        create_session_factory,
        run_migrations,
    )
    from domainsmanager_persistence.models import GlobalSetting
    from tests.database import sqlite_database

    db = sqlite_database(tmp_path / "webhook-empty-blocklist.db")
    await run_migrations(db)
    engine = create_engine(db)
    sessions = create_session_factory(engine)
    now = datetime(2026, 12, 30, tzinfo=UTC)
    try:
        async with sessions.begin() as session:
            session.add(
                GlobalSetting(
                    key="webhook_blocked_cidrs",
                    value="",
                    version=1,
                    updated_at=now,
                )
            )
        effective = await notifier.delivery_settings(sessions)
        assert effective.webhook_blocked_cidrs == ""
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_filtered_network_backend_enforces_total_timeout_across_unreachable_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import socket
    import time

    import httpcore

    observed_timeouts: list[float | None] = []
    cancelled_ips: list[str] = []

    class HangingBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            observed_timeouts.append(timeout)
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                cancelled_ips.append(host)
                raise
            return object()

    policy = WebhookEgressPolicy.from_raw(
        blocked_cidrs=DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT,
        allowed_cidrs="",
    )
    backend = FilteredAsyncNetworkBackend(
        policy,
        inner=HangingBackend(),
        happy_eyeballs_delay=0.01,
    )
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(host: str, port: int, **_kwargs: Any):
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (f"93.184.216.{30 + idx}", port),
            )
            for idx in range(5)
        ]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)

    started = time.monotonic()
    with pytest.raises(httpcore.ConnectTimeout):
        await backend.connect_tcp("multi-blackhole.example.test", 443, timeout=0.08)
    elapsed = time.monotonic() - started

    assert elapsed < 0.35
    assert len(observed_timeouts) >= 2
    assert all(
        value is not None and 0.0 <= value <= 0.08 for value in observed_timeouts
    )
    assert len(cancelled_ips) == len(observed_timeouts)


@pytest.mark.asyncio
async def test_filtered_network_backend_happy_eyeballs_interleaves_and_falls_back_on_blackhole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import socket

    import httpcore

    attempted: list[str] = []
    cancelled: list[str] = []

    class FakeStream:
        def __init__(self, ip: str) -> None:
            self.ip = ip
            self.closed = False

        async def aclose(self) -> None:
            self.closed = True

    class DualStackBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            attempted.append(host)
            if ":" in host:
                try:
                    await asyncio.sleep(5.0)
                except asyncio.CancelledError:
                    cancelled.append(host)
                    raise
            return FakeStream(host)

    policy = WebhookEgressPolicy.from_raw(
        blocked_cidrs=DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT,
        allowed_cidrs="",
    )
    backend = FilteredAsyncNetworkBackend(
        policy,
        inner=DualStackBackend(),
        happy_eyeballs_delay=0.02,
    )
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(host: str, port: int, **_kwargs: Any):
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:2800:220:1::1", port)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:2800:220:1::2", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.35", port)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)

    stream = await backend.connect_tcp("dualstack.example.test", 443, timeout=1.0)
    assert isinstance(stream, FakeStream)
    # RFC 8305 双栈交错：第 1 个 IPv6 黑洞后，20ms 即尝试交错到第 2 位的 IPv4 并成功。
    assert attempted == ["2606:2800:220:1::1", "93.184.216.34"]
    assert stream.ip == "93.184.216.34"
    assert not stream.closed
    assert cancelled == ["2606:2800:220:1::1"]


@pytest.mark.asyncio
async def test_filtered_network_backend_caps_candidates_and_times_out_slow_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import socket

    import httpcore

    attempted: list[str] = []

    class FailingBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            attempted.append(host)
            raise httpcore.ConnectError("connection refused")

    policy = WebhookEgressPolicy.from_raw(
        blocked_cidrs=DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT,
        allowed_cidrs="",
    )
    backend = FilteredAsyncNetworkBackend(
        policy,
        inner=FailingBackend(),
        happy_eyeballs_delay=0.01,
        max_candidates=4,
    )
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(host: str, port: int, **_kwargs: Any):
        if host == "slow-dns.example.test":
            await asyncio.sleep(1.0)
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
            ]
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (f"93.184.216.{10 + idx}", port),
            )
            for idx in range(12)
        ]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)

    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("many-ips.example.test", 443, timeout=1.0)
    assert len(attempted) == 4

    with pytest.raises(httpcore.ConnectTimeout):
        await backend.connect_tcp("slow-dns.example.test", 443, timeout=0.05)


@pytest.mark.asyncio
async def test_filtered_network_backend_closes_extra_streams_without_interrupting_aclose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import socket

    import httpcore

    release_both = asyncio.Event()
    started = 0
    created_streams: list[Any] = []

    class SlowCloseStream:
        def __init__(self, ip: str) -> None:
            self.ip = ip
            self.closed = False

        async def aclose(self) -> None:
            await asyncio.sleep(0.02)
            self.closed = True

    class RacingBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            nonlocal started
            started += 1
            if started == 2:
                release_both.set()
            await release_both.wait()
            stream = SlowCloseStream(host)
            created_streams.append(stream)
            return stream

    policy = WebhookEgressPolicy.from_raw(
        blocked_cidrs=DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT,
        allowed_cidrs="",
    )
    backend = FilteredAsyncNetworkBackend(
        policy,
        inner=RacingBackend(),
        happy_eyeballs_delay=0.01,
    )
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(host: str, port: int, **_kwargs: Any):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.35", port)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)

    winner = await backend.connect_tcp("race.example.test", 443, timeout=1.0)
    assert len(created_streams) == 2
    loser = next(stream for stream in created_streams if stream is not winner)
    assert not winner.closed
    assert loser.closed


@pytest.mark.asyncio
async def test_filtered_network_backend_closes_winner_stream_when_cancelled_during_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import socket

    import httpcore

    loser_cancelling = asyncio.Event()
    loser_finished_cleanup = False
    winner_stream_ref: list[Any] = []

    class TrackedStream:
        def __init__(self, ip: str) -> None:
            self.ip = ip
            self.closed = False

        async def aclose(self) -> None:
            await asyncio.sleep(0.01)
            self.closed = True

    class CleanupRaceBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            nonlocal loser_finished_cleanup
            if host == "93.184.216.34":
                try:
                    await asyncio.sleep(5.0)
                finally:
                    loser_cancelling.set()
                    await asyncio.sleep(0.03)
                    loser_finished_cleanup = True
            stream = TrackedStream(host)
            winner_stream_ref.append(stream)
            return stream

    policy = WebhookEgressPolicy.from_raw(
        blocked_cidrs=DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT,
        allowed_cidrs="",
    )
    backend = FilteredAsyncNetworkBackend(
        policy,
        inner=CleanupRaceBackend(),
        happy_eyeballs_delay=0.01,
    )
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(host: str, port: int, **_kwargs: Any):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.35", port)),
        ]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)

    connect_task = asyncio.create_task(
        backend.connect_tcp("cancel-cleanup.example.test", 443, timeout=1.0)
    )
    await loser_cancelling.wait()
    connect_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await connect_task

    assert loser_finished_cleanup
    assert len(winner_stream_ref) == 1
    assert winner_stream_ref[0].closed


@pytest.mark.asyncio
async def test_filtered_network_backend_closes_all_streams_under_cancelled_anyio_scope() -> (
    None
):
    import anyio

    class CheckpointStream:
        def __init__(self) -> None:
            self.closed = False

        async def aclose(self) -> None:
            await anyio.lowlevel.checkpoint()
            self.closed = True

    first = CheckpointStream()
    second = CheckpointStream()
    with anyio.CancelScope() as scope:
        scope.cancel()
        await FilteredAsyncNetworkBackend._close_streams([first, second])

    assert first.closed
    assert second.closed
