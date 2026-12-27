from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Any, ClassVar
from uuid import uuid4

import pytest
from pydantic import ValidationError

from domainsmanager_api import notifier
from domainsmanager_api.runtime_policies import RuntimePolicies
from domainsmanager_api.schemas.notifications import CreateNotificationRuleRequest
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
