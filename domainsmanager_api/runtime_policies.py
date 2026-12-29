"""数据库驱动的全局业务运行策略模型。

按 AGENTS.md 与 ADR-0003 约束，`.env` 与 `Settings` 仅负责无数据库全新启动时的必需项；
本模块集中承载全部可由管理员在 `global_setting` 表中维护的业务策略默认值与跨字段校验。
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from domainsmanager_api.webhook_egress import (
    DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT,
    parse_webhook_cidrs,
)
from domainsmanager_lookup import parse_dns_upstreams


class RuntimePolicies(BaseModel):
    model_config = ConfigDict(extra="ignore")

    registration_enabled: bool = False
    anti_bot_mode: Literal["disabled", "image_captcha", "turnstile"] = "disabled"
    captcha_rotate: bool = True
    captcha_offset: bool = True
    captcha_warp: bool = True
    pow_mode: Literal["disabled", "pbkdf2_sha256"] = "disabled"
    pow_difficulty: Literal["easy", "medium", "hard"] = "medium"
    pow_pool_size: int = Field(default=1000, ge=0, le=50_000)
    pow_pool_refill_threshold_percent: int = Field(default=60, ge=0, le=100)
    turnstile_site_key: str = ""
    turnstile_secret_key: str = ""
    email_verification_enabled: bool = False
    email_domain_allowlist: str = ""
    normal_rate_limit_attempts: int = Field(default=300, ge=1, le=10_000)
    normal_rate_limit_window_seconds: int = Field(default=120, ge=1, le=86_400)
    expensive_rate_limit_attempts: int = Field(default=30, ge=1, le=10_000)
    expensive_rate_limit_window_seconds: int = Field(default=120, ge=1, le=86_400)
    # 匿名接口 IP 限流默认关闭且仅信任 X-Real-IP，避免未正确透传代理头或 CDN 回源拓扑下误伤边缘节点 IP。
    anonymous_ip_rate_limit_enabled: bool = False
    check_interval_seconds: int = Field(default=604_800, ge=1)
    successful_refresh_ttl_seconds: int = Field(default=1_800, ge=0)
    dns_upstreams: str = ""
    task_lease_seconds: int = Field(default=120, ge=1)
    task_max_attempts: int = Field(default=5, ge=1)
    task_retry_base_seconds: int = Field(default=60, ge=0)
    task_retry_max_seconds: int = Field(default=3600, ge=0)
    worker_poll_interval_seconds: float = Field(default=1.0, gt=0)
    scheduler_poll_interval_seconds: float = Field(default=10.0, gt=0)
    scheduler_batch_size: int = Field(default=100, ge=1)
    notification_delivery_timeout_seconds: float = Field(default=10.0, gt=0)
    notification_worker_poll_interval_seconds: float = Field(default=1.0, gt=0)
    notification_max_attempts: int = Field(default=5, ge=1)
    notification_retry_base_seconds: int = Field(default=60, ge=0)
    notification_retry_max_seconds: int = Field(default=3600, ge=0)
    webhook_proxy_url: str | None = None
    webhook_blocked_cidrs: str = DEFAULT_WEBHOOK_BLOCKED_CIDRS_TEXT
    webhook_allowed_cidrs: str = ""
    smtp_enabled: bool = True
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_from: str | None = None
    smtp_username: str | None = None
    smtp_password: str | SecretStr | None = None
    smtp_encryption: Literal["none", "starttls", "ssl_tls"] = "starttls"

    @model_validator(mode="after")
    def validate_combinations(self) -> RuntimePolicies:
        if self.task_retry_max_seconds < self.task_retry_base_seconds:
            raise ValueError(
                "task retry max seconds must not be less than the base delay"
            )
        if self.notification_retry_max_seconds < self.notification_retry_base_seconds:
            raise ValueError(
                "notification retry max seconds must not be less than the base delay"
            )
        if self.anti_bot_mode == "turnstile" and (
            not self.turnstile_site_key.strip() or not self.turnstile_secret_key.strip()
        ):
            raise ValueError(
                "turnstile_site_key and turnstile_secret_key are required "
                "when anti_bot_mode is turnstile"
            )
        if self.webhook_proxy_url:
            proxy = urlsplit(self.webhook_proxy_url)
            if (
                proxy.scheme not in {"http", "https", "socks5", "socks5h"}
                or not proxy.hostname
            ):
                raise ValueError(
                    "webhook_proxy_url must be an HTTP, HTTPS, or SOCKS5 URL"
                )
            if proxy.fragment:
                raise ValueError("webhook_proxy_url must not contain a fragment")
        parse_webhook_cidrs(
            self.webhook_blocked_cidrs, field_name="webhook_blocked_cidrs"
        )
        parse_webhook_cidrs(
            self.webhook_allowed_cidrs, field_name="webhook_allowed_cidrs"
        )
        parse_dns_upstreams(self.dns_upstreams)
        return self
