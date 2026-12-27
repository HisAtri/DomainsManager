from domainsmanager_api.email_renderer import (
    load_email_template,
    render_notification_email,
    render_verification_email,
)


def test_loads_html_template_from_package() -> None:
    template = load_email_template()

    assert "$title" in template.template
    # 页脚应保持单列 <td>，避免与正文单列结构错位。
    assert template.template.count("<td ") == 4


def test_renders_expiration_warning_with_domain_and_without_internal_ids() -> None:
    rendered = render_notification_email(
        {
            "type": "domain.expiration_warning",
            "created_at": "2026-08-30T10:00:00Z",
            "data": {
                "domain": "example.com",
                "domain_id": "11111111-2222-3333-4444-555555555555",
                "check_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "expires_at": "2026-09-06T10:00:00+00:00",
                "days_before": 7,
            },
        },
        site_name="我的域名中心",
    )

    assert rendered.subject == "我的域名中心：域名即将到期（example.com）"
    assert "example.com" in rendered.html
    assert "example.com" in rendered.text
    assert "2026-09-06 10:00 UTC" in rendered.html
    assert "约 7 天" in rendered.text
    assert "到期前 7 天" in rendered.html
    # 严禁向用户邮件泄露内部事件类型名称或 UUID
    for forbidden in (
        "domain.expiration_warning",
        "domain_id",
        "check_id",
        "11111111-2222-3333-4444-555555555555",
        "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    ):
        assert forbidden not in rendered.html
        assert forbidden not in rendered.text


def test_renders_status_changed_and_query_failed_in_plain_chinese() -> None:
    changed = render_notification_email(
        {
            "type": "domain.status_changed",
            "created_at": "2026-08-30T10:00:00Z",
            "data": {
                "domain": "测试.中国",
                "domain_ascii": "xn--0zwm56d.xn--fiqs8s",
                "domain_id": "11111111-2222-3333-4444-555555555555",
                "changed_fields": ["statuses", "nameservers"],
            },
        },
        site_name="我的域名中心",
    )
    assert "测试.中国 (xn--0zwm56d.xn--fiqs8s)" in changed.subject
    assert "域名状态、DNS 服务器" in changed.html
    assert "domain.status_changed" not in changed.html

    failed = render_notification_email(
        {
            "type": "domain.query_failed",
            "created_at": "2026-08-30T10:00:00Z",
            "data": {
                "domain": "<unsafe>.example",
                "error_code": "rate_limited",
            },
        },
        site_name="我的域名中心",
    )
    assert "&lt;unsafe&gt;.example" in failed.html
    assert "<unsafe>" not in failed.html
    assert "上游查询服务触发限流" in failed.html
    assert "rate_limited" not in failed.html
    assert "domain.query_failed" not in failed.html


def test_renders_a_dedicated_verification_email() -> None:
    rendered = render_verification_email(
        site_name="我的域名中心",
        verification_url="https://console.example.test/email/verify#token=abc",
    )

    assert rendered.subject == "我的域名中心：验证邮箱地址"
    assert "验证您的邮箱地址" in rendered.html
    assert "验证邮箱地址</a>" in rendered.html
    assert "域名监控通知" not in rendered.html
