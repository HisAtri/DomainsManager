from __future__ import annotations

import asyncio
import smtplib
import ssl
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from domainsmanager_api.email_renderer import (
    render_notification_email,
    render_verification_email,
)
from domainsmanager_api.global_setting_registry import GLOBAL_SETTING_BY_KEY
from domainsmanager_api.runtime_policies import RuntimePolicies
from domainsmanager_api.webhook_egress import (
    WebhookDestinationBlockedError,
    WebhookDirectTransport,
    WebhookEgressPolicy,
)
from domainsmanager_application.notifications import (
    NotificationDeliveryFailure,
    NotificationDeliveryResult,
    NotificationDeliverySuppressed,
    OutboxMessage,
)
from domainsmanager_persistence.models import GlobalSetting, ManagedDomain

NOTIFICATION_CONFIGURATION_KEYS = frozenset(
    key
    for key, definition in GLOBAL_SETTING_BY_KEY.items()
    if definition.group == "通知设置"
)
LEGACY_SMTP_KEYS = frozenset({"smtp_starttls"})


async def delivery_settings(
    sessions: async_sessionmaker[AsyncSession],
) -> RuntimePolicies:
    async with sessions() as session:
        rows = {
            row.key: row.value
            for row in (
                await session.execute(
                    select(GlobalSetting).where(
                        GlobalSetting.key.in_(
                            NOTIFICATION_CONFIGURATION_KEYS | LEGACY_SMTP_KEYS
                        )
                    )
                )
            ).scalars()
        }
    default_policies = RuntimePolicies().model_dump()
    values: dict[str, object] = {}
    for key, raw in rows.items():
        definition = GLOBAL_SETTING_BY_KEY.get(key)
        if definition is None:
            # 仅当新键 smtp_encryption 不存在时回退读取历史 smtp_starttls，避免扫描顺序随机覆盖新配置。
            if key == "smtp_starttls" and "smtp_encryption" not in rows:
                values["smtp_encryption"] = "starttls" if raw == "true" else "none"
            continue
        if definition.kind == "boolean":
            values[key] = raw == "true"
        elif definition.kind == "integer":
            values[key] = int(raw)
        elif definition.kind == "number":
            values[key] = float(raw)
        elif definition.kind == "choice":
            values[key] = raw
        elif definition.kind == "string":
            # 与 resources.py 保持一致：非空 str 字段（如被管理员清空的黑名单）保留 ""，避免转为 None 触发校验失败。
            values[key] = raw or None if default_policies.get(key) is None else raw
        else:
            values[key] = raw or None
    return RuntimePolicies.model_validate({**default_policies, **values})


async def deliver(
    message: OutboxMessage,
    sessions: async_sessionmaker[AsyncSession],
) -> NotificationDeliveryResult:
    policies = await delivery_settings(sessions)
    if message.channel == "webhook":
        url = message.channel_config.get("webhook_url")
        if not isinstance(url, str):
            raise NotificationDeliveryFailure(
                "configuration_error",
                "Webhook endpoint is not configured",
                retryable=False,
            )
        client_kwargs: dict[str, object] = {
            "trust_env": False,
            "verify": True,
            "follow_redirects": False,
            "timeout": policies.notification_delivery_timeout_seconds,
        }
        if policies.webhook_proxy_url:
            # 代理模式下完全交由代理端解析与转发，本地不做 DNS 查询与目标 IP 拦截。
            client_kwargs["proxy"] = policies.webhook_proxy_url
        else:
            egress_policy = WebhookEgressPolicy.from_raw(
                blocked_cidrs=policies.webhook_blocked_cidrs,
                allowed_cidrs=policies.webhook_allowed_cidrs,
            )
            client_kwargs["transport"] = WebhookDirectTransport(egress_policy)
        try:
            async with (
                httpx.AsyncClient(**client_kwargs) as client,
                client.stream(
                    "POST",
                    url,
                    json=message.payload,
                    headers={"User-Agent": "DomainsManager-Webhooks/1.0"},
                ) as response,
            ):
                status_code = response.status_code
                retry_after = (
                    response.headers.get("Retry-After") if status_code == 429 else None
                )
        except WebhookDestinationBlockedError as error:
            raise NotificationDeliveryFailure(
                "blocked_destination",
                "Webhook destination is blocked by policy",
                retryable=False,
            ) from error
        except httpx.ProxyError as error:
            raise NotificationDeliveryFailure(
                "proxy_error", "Webhook proxy connection failed", retryable=True
            ) from error
        except httpx.TimeoutException as error:
            raise NotificationDeliveryFailure(
                "network_error", "Webhook connection timed out", retryable=True
            ) from error
        except httpx.ConnectError as error:
            if _caused_by_tls_error(error):
                raise NotificationDeliveryFailure(
                    "tls_error", "Webhook TLS verification failed", retryable=False
                ) from error
            raise NotificationDeliveryFailure(
                "network_error", "Webhook connection failed", retryable=True
            ) from error
        except (httpx.NetworkError, httpx.ProtocolError) as error:
            raise NotificationDeliveryFailure(
                "network_error", "Webhook connection was interrupted", retryable=True
            ) from error

        if 200 <= status_code < 300:
            return NotificationDeliveryResult("success", status_code)
        if status_code in {301, 302, 303, 307, 308}:
            raise NotificationDeliveryFailure(
                "redirect_rejected",
                "Webhook redirect was rejected",
                response_status_code=status_code,
                retryable=False,
            )
        if status_code == 429:
            raise NotificationDeliveryFailure(
                "rate_limited",
                "Webhook endpoint rate limited the request",
                response_status_code=status_code,
                retryable=True,
                retry_after=_parse_retry_after(retry_after),
            )
        status_class = f"{status_code // 100}**"
        raise NotificationDeliveryFailure(
            "http_error",
            f"Webhook endpoint returned {status_class}",
            response_status_code=status_code,
            retryable=status_code == 408 or 500 <= status_code < 600,
        )
    if message.channel != "email" or not message.recipient_email:
        raise NotificationDeliveryFailure(
            "configuration_error",
            "Email notification has no recipient",
            retryable=False,
        )
    if not policies.smtp_enabled:
        raise NotificationDeliverySuppressed("SMTP service is disabled")
    site_name = await _site_name(sessions)
    email_message = await _enrich_email_domain(message, sessions)
    try:
        await asyncio.to_thread(_send_email, email_message, policies, site_name)
    except ValueError as error:
        raise NotificationDeliveryFailure(
            "configuration_error",
            str(error) or "SMTP is not configured",
            retryable=False,
        ) from error
    except smtplib.SMTPAuthenticationError as error:
        raise NotificationDeliveryFailure(
            "auth_error",
            "SMTP authentication failed",
            retryable=False,
        ) from error
    except smtplib.SMTPRecipientsRefused as error:
        codes = [code for code, _ in error.recipients.values()]
        retryable = bool(codes) and all(400 <= code < 500 for code in codes)
        raise NotificationDeliveryFailure(
            "recipient_rejected",
            "SMTP server rejected recipient address",
            retryable=retryable,
        ) from error
    except smtplib.SMTPResponseException as error:
        retryable = 400 <= error.smtp_code < 500
        raise NotificationDeliveryFailure(
            "smtp_error",
            f"SMTP server returned {error.smtp_code}",
            retryable=retryable,
        ) from error
    except ssl.SSLError as error:
        raise NotificationDeliveryFailure(
            "tls_error",
            "SMTP TLS verification failed",
            retryable=False,
        ) from error
    except (smtplib.SMTPException, OSError, TimeoutError) as error:
        raise NotificationDeliveryFailure(
            "network_error",
            "SMTP delivery failed due to network error",
            retryable=True,
        ) from error
    return NotificationDeliveryResult("success")


async def send_verification_email(
    recipient: str,
    verification_url: str,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    effective = await delivery_settings(sessions)
    if not effective.smtp_enabled:
        raise NotificationDeliverySuppressed("SMTP service is disabled")
    site_name = await _site_name(sessions)
    rendered = render_verification_email(
        site_name=site_name, verification_url=verification_url
    )
    await asyncio.to_thread(
        _send_rendered_email,
        recipient,
        rendered.subject,
        rendered.text,
        rendered.html,
        effective,
    )


async def send_test_email(
    recipient: str, sessions: async_sessionmaker[AsyncSession]
) -> None:
    effective = await delivery_settings(sessions)
    if not effective.smtp_enabled:
        raise NotificationDeliverySuppressed("SMTP service is disabled")
    site_name = await _site_name(sessions)
    rendered = render_notification_email(
        {"type": "email.test", "data": {"message": "SMTP configuration is working."}},
        site_name=site_name,
    )
    await asyncio.to_thread(
        _send_rendered_email,
        recipient,
        f"{site_name}：SMTP 测试邮件",
        rendered.text,
        rendered.html,
        effective,
    )


def _caused_by_tls_error(error: BaseException) -> bool:
    current: BaseException | None = error
    while current is not None:
        if isinstance(current, ssl.SSLError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _parse_retry_after(value: str | None) -> timedelta | None:
    if not value:
        return None
    try:
        return timedelta(seconds=max(0, int(value)))
    except ValueError:
        try:
            at = parsedate_to_datetime(value)
            if at.tzinfo is None:
                at = at.replace(tzinfo=UTC)
            return max(at - datetime.now(UTC), timedelta(0))
        except (TypeError, ValueError, OverflowError):
            return None


async def _enrich_email_domain(
    message: OutboxMessage, sessions: async_sessionmaker[AsyncSession]
) -> OutboxMessage:
    """兼容历史未写入 domain 字段的 Outbox 记录，发信前按 domain_id 补全可读域名。"""
    data = message.payload.get("data")
    if not isinstance(data, dict) or data.get("domain"):
        return message
    raw_domain_id = data.get("domain_id")
    if not isinstance(raw_domain_id, str):
        return message
    try:
        domain_id = UUID(raw_domain_id)
    except ValueError:
        return message
    async with sessions() as session:
        row = (
            await session.execute(
                select(ManagedDomain.name_unicode, ManagedDomain.name_ascii).where(
                    ManagedDomain.id == domain_id
                )
            )
        ).one_or_none()
    if row is None:
        return message
    enriched_data = {**data, "domain": row.name_unicode}
    if row.name_unicode != row.name_ascii:
        enriched_data["domain_ascii"] = row.name_ascii
    return replace(message, payload={**message.payload, "data": enriched_data})


async def _site_name(sessions: async_sessionmaker[AsyncSession]) -> str:
    definition = GLOBAL_SETTING_BY_KEY["site_name"]
    async with sessions() as session:
        configured = await session.scalar(
            select(GlobalSetting.value).where(GlobalSetting.key == definition.key)
        )
    return (
        configured.strip()
        if configured and configured.strip()
        else str(definition.default())
    )


def _send_email(
    message: OutboxMessage, settings: RuntimePolicies, site_name: str
) -> None:
    rendered = render_notification_email(message.payload, site_name=site_name)
    _send_rendered_email(
        message.recipient_email,
        rendered.subject,
        rendered.text,
        rendered.html,
        settings,
    )


def _send_rendered_email(
    recipient: str,
    subject: str,
    text: str,
    html: str,
    settings: RuntimePolicies,
) -> None:
    if not settings.smtp_host or not settings.smtp_from:
        raise ValueError("SMTP is not configured")
    email = EmailMessage()
    email["From"], email["To"] = settings.smtp_from, recipient
    email["Subject"] = subject
    email.set_content(text)
    email.add_alternative(html, subtype="html")
    username = settings.smtp_username or settings.smtp_from
    raw_password = settings.smtp_password
    # 从环境变量读取时 smtp_password 为 Pydantic SecretStr，需先解包再传入 smtplib.login。
    password = (
        raw_password.get_secret_value()
        if hasattr(raw_password, "get_secret_value")
        else raw_password
    )
    # 显式使用系统默认 CA 信任链与主机名校验，避免 smtplib 默认跳过 TLS 证书验证。
    tls_context = ssl.create_default_context()
    if settings.smtp_encryption == "ssl_tls":
        client_cm = smtplib.SMTP_SSL(
            settings.smtp_host,
            settings.smtp_port,
            timeout=settings.notification_delivery_timeout_seconds,
            context=tls_context,
        )
    else:
        client_cm = smtplib.SMTP(
            settings.smtp_host,
            settings.smtp_port,
            timeout=settings.notification_delivery_timeout_seconds,
        )
    with client_cm as client:
        if settings.smtp_encryption == "starttls":
            client.starttls(context=tls_context)
        if username and password:
            client.login(username, password)
        client.send_message(email)
