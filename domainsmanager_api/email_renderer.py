from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from importlib.resources import files
from string import Template
from typing import Any

_TEMPLATE_PACKAGE = "domainsmanager_api.email_templates"
_NOTIFICATION_TEMPLATE = "notification.html"
_VERIFICATION_TEMPLATE = "verification.html"

_EVENT_PRESENTATION: dict[str, tuple[str, str]] = {
    "domain.expiration_warning": (
        "域名即将到期",
        "以下监控域名已进入到期提醒窗口，请及时核对并处理续费，避免服务中断。",
    ),
    "domain.status_changed": (
        "域名状态发生变化",
        "检测到以下监控域名的关键信息发生变化，请确认是否为预期变更。",
    ),
    "domain.query_failed": (
        "域名查询失败",
        "以下监控域名最近一次信息查询未能完成，系统将按既定策略继续监测。",
    ),
    "email.test": (
        "SMTP 测试邮件",
        "这是一封测试邮件，说明当前站点的邮件通知服务已可正常发送。",
    ),
}

_CHANGED_FIELD_LABELS: dict[str, str] = {
    "statuses": "域名状态",
    "nameservers": "DNS 服务器",
    "registrar_name": "注册商",
    "registrar_expires_at": "注册商到期时间",
    "registry_expires_at": "注册局到期时间",
    "expires_at": "到期时间",
    "expiration_status": "生命周期状态",
    "registered_at": "注册时间",
    "updated_at": "更新时间",
    "dnssec_enabled": "DNSSEC 状态",
}

_ERROR_CODE_LABELS: dict[str, str] = {
    "rate_limited": "上游查询服务触发限流，稍后将自动重试",
    "temporary_failure": "上游查询超时或网络临时故障，稍后将自动重试",
    "not_found": "未查询到该域名的公开注册信息",
    "unsupported": "暂不支持该域名后缀的自动查询",
    "invalid_domain": "域名格式无效",
    "unexpected_response": "上游返回了无法解析的响应数据",
}


@dataclass(frozen=True, slots=True)
class RenderedEmail:
    subject: str
    text: str
    html: str


def load_email_template(name: str = _NOTIFICATION_TEMPLATE) -> Template:
    """Load a packaged email template by filename.

    Keeping templates as package resources makes this work both from the source
    tree and after the application is built into a wheel.
    """
    return Template(files(_TEMPLATE_PACKAGE).joinpath(name).read_text(encoding="utf-8"))


def render_notification_email(
    payload: dict[str, Any], *, site_name: str
) -> RenderedEmail:
    """将通知载荷渲染为面向最终用户的中文邮件，不暴露内部事件名或 UUID。"""
    event_type = str(payload.get("type", "notification"))
    title, summary = _EVENT_PRESENTATION.get(
        event_type, ("域名监控通知", "您有一条新的域名监控通知。")
    )
    raw_data = payload.get("data")
    data = raw_data if isinstance(raw_data, dict) else {}
    created_at_dt = _parse_datetime(payload.get("created_at"))
    created_at_text = _format_datetime(created_at_dt, payload.get("created_at"))

    domain_display = _format_domain_name(data)
    fields = _build_user_fields(event_type, data, domain_display, created_at_dt)
    details = _detail_rows(fields)

    subject = (
        f"{site_name}：{title}（{domain_display}）"
        if domain_display
        else f"{site_name}：{title}"
    )
    html = load_email_template().substitute(
        site_name=escape(site_name),
        title=escape(title),
        summary=escape(summary),
        details=details,
        created_at=escape(created_at_text),
    )
    text = "\n".join(
        [
            title,
            summary,
            *(_text_rows(fields)),
            f"通知时间：{created_at_text}",
        ]
    )
    return RenderedEmail(subject=subject, text=text, html=html)


def render_verification_email(
    *, site_name: str, verification_url: str, expires_in_minutes: int = 30
) -> RenderedEmail:
    safe_site_name = escape(site_name)
    safe_url = escape(verification_url, quote=True)
    html = load_email_template(_VERIFICATION_TEMPLATE).substitute(
        site_name=safe_site_name,
        verification_url=safe_url,
        expires_in_minutes=expires_in_minutes,
    )
    text = "\n".join(
        [
            f"{site_name}：验证您的邮箱地址",
            "请打开以下链接完成邮箱验证。验证完成后，此邮箱才能接收域名通知。",
            verification_url,
            f"该链接将在 {expires_in_minutes} 分钟后失效；若非本人操作，请忽略此邮件。",
        ]
    )
    return RenderedEmail(subject=f"{site_name}：验证邮箱地址", text=text, html=html)


def _format_domain_name(data: dict[str, Any]) -> str | None:
    domain = str(data.get("domain") or "").strip()
    if not domain:
        return None
    ascii_name = str(data.get("domain_ascii") or "").strip()
    if ascii_name and ascii_name.lower() != domain.lower():
        return f"{domain} ({ascii_name})"
    return domain


def _build_user_fields(
    event_type: str,
    data: dict[str, Any],
    domain_display: str | None,
    created_at: datetime | None,
) -> dict[str, str]:
    fields: dict[str, str] = {}
    if domain_display:
        fields["域名"] = domain_display

    if event_type == "domain.expiration_warning":
        expires_at = _parse_datetime(data.get("expires_at"))
        fields["到期时间"] = _format_datetime(expires_at, data.get("expires_at"))
        remaining = _format_remaining_days(expires_at, created_at)
        if remaining is not None:
            fields["剩余时间"] = remaining
        days_before = data.get("days_before")
        if isinstance(days_before, int) and not isinstance(days_before, bool):
            fields["提醒规则"] = f"到期前 {days_before} 天"
    elif event_type == "domain.status_changed":
        raw_changed = data.get("changed_fields")
        if isinstance(raw_changed, list) and raw_changed:
            labels = [
                _CHANGED_FIELD_LABELS.get(str(item), str(item)) for item in raw_changed
            ]
            fields["变更项目"] = "、".join(dict.fromkeys(labels))
        else:
            fields["变更项目"] = "域名监控信息已更新"
    elif event_type == "domain.query_failed":
        code = str(data.get("error_code") or "").strip()
        fields["失败原因"] = _ERROR_CODE_LABELS.get(
            code, "域名信息查询未能完成，请登录控制台查看详情"
        )
    elif event_type == "email.test":
        fields["检测结果"] = "SMTP 邮件服务配置正常，可以正常接收域名通知。"

    if not fields:
        fields["通知摘要"] = "请登录控制台查看相关域名详情。"
    return fields


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _format_datetime(parsed: datetime | None, fallback: Any) -> str:
    if parsed is not None:
        return parsed.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    text = str(fallback or "").strip()
    return text or "-"


def _format_remaining_days(
    expires_at: datetime | None, reference: datetime | None
) -> str | None:
    if expires_at is None or reference is None:
        return None
    delta_seconds = (expires_at - reference).total_seconds()
    if delta_seconds <= 0:
        return "已到期"
    days = int(delta_seconds // 86_400)
    if days == 0:
        return "不足 1 天"
    return f"约 {days} 天"


def _detail_rows(fields: dict[str, str]) -> str:
    return "".join(
        "<tr>"
        f'<td style="width:34%;padding:11px 14px;border-bottom:1px solid #e2e8f0;font-size:13px;color:#64748b;">{escape(key)}</td>'
        f'<td style="padding:11px 14px;border-bottom:1px solid #e2e8f0;font-size:13px;color:#0f172a;font-weight:500;word-break:break-word;">{escape(value)}</td>'
        "</tr>"
        for key, value in fields.items()
    )


def _text_rows(fields: dict[str, str]) -> list[str]:
    return [f"{key}：{value}" for key, value in fields.items()]
