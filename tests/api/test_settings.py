import pytest
from pydantic import ValidationError

from domainsmanager_api.runtime_policies import RuntimePolicies
from domainsmanager_api.settings import Settings


@pytest.mark.unit
def test_settings_load_prefixed_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DOMAINSMANAGER_SERVER_HOST", "0.0.0.0")
    monkeypatch.setenv("DOMAINSMANAGER_SERVER_PORT", "8080")
    monkeypatch.setenv("DOMAINSMANAGER_REGISTRATION_ENABLED", "true")
    monkeypatch.setenv("DOMAINSMANAGER_DATABASE_TYPE", "postgresql")
    monkeypatch.setenv("DOMAINSMANAGER_DATABASE_HOST", "db.example")
    monkeypatch.setenv("DOMAINSMANAGER_DATABASE_NAME", "domains")
    monkeypatch.setenv("DOMAINSMANAGER_DATABASE_USER", "app")

    settings = Settings(_env_file=None)

    assert settings.server_host == "0.0.0.0"
    assert settings.server_port == 8080
    # 业务运行策略已从 Settings / .env 移除，即使环境变量存在也不会出现在 Settings 中。
    assert not hasattr(settings, "registration_enabled")
    assert not hasattr(settings, "check_interval_seconds")
    assert not hasattr(settings, "smtp_password")
    database = settings.database_config()
    assert database.host == "db.example"
    assert database.name == "domains"
    assert database.user == "app"


@pytest.mark.unit
def test_settings_default_to_local_only_server() -> None:
    settings = Settings(_env_file=None)

    assert settings.server_host == "127.0.0.1"
    assert settings.server_port == 7920
    assert not hasattr(settings, "database_url")


@pytest.mark.unit
def test_settings_accept_nonempty_auth_secrets() -> None:
    settings = Settings(
        _env_file=None,
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )

    assert settings.jwt_secret_key is not None
    assert settings.jwt_secret_key.get_secret_value() == "x"
    assert settings.refresh_token_pepper is not None
    assert settings.refresh_token_pepper.get_secret_value() == "y"
    assert "x" not in repr(settings.jwt_secret_key)


@pytest.mark.unit
def test_runtime_policies_defaults_and_validation() -> None:
    policies = RuntimePolicies()
    assert policies.registration_enabled is False
    assert policies.anonymous_ip_rate_limit_enabled is False
    assert policies.pow_mode == "disabled"
    assert policies.pow_pool_size == 1000
    assert policies.pow_pool_refill_threshold_percent == 60
    assert policies.check_interval_seconds == 604_800

    with pytest.raises(ValidationError):
        RuntimePolicies(pow_pool_refill_threshold_percent=-1)
    with pytest.raises(ValidationError):
        RuntimePolicies(pow_pool_refill_threshold_percent=101)
    with pytest.raises(ValidationError):
        RuntimePolicies(pow_pool_size=-1)

    with pytest.raises(ValidationError, match="must not be less"):
        RuntimePolicies(
            task_retry_base_seconds=60,
            task_retry_max_seconds=30,
        )
    with pytest.raises(ValidationError, match="must not be less"):
        RuntimePolicies(
            notification_retry_base_seconds=60,
            notification_retry_max_seconds=30,
        )
    with pytest.raises(ValidationError, match="HTTP, HTTPS, or SOCKS5"):
        RuntimePolicies(webhook_proxy_url="ftp://proxy.example:21")

    assert policies.dns_upstreams == ""
    valid_dns = RuntimePolicies(
        dns_upstreams="https://1.1.1.1/dns-query\ntls://dns.google\nudp://9.9.9.9"
    )
    assert "https://1.1.1.1/dns-query" in valid_dns.dns_upstreams
    with pytest.raises(ValidationError, match="udp://"):
        RuntimePolicies(dns_upstreams="1.1.1.1")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("username", "password"),
    [("admin", None), (None, "password")],
)
def test_bootstrap_admin_settings_must_be_configured_together(
    username: str | None,
    password: str | None,
) -> None:
    with pytest.raises(ValidationError, match="must be configured together"):
        Settings(
            _env_file=None,
            bootstrap_admin_username=username,
            bootstrap_admin_password=password,
        )


@pytest.mark.unit
def test_samesite_none_requires_secure_cookie() -> None:
    with pytest.raises(ValidationError, match="refresh_cookie_secure"):
        Settings(
            _env_file=None,
            refresh_cookie_samesite="none",
            refresh_cookie_secure=False,
        )
    valid = Settings(
        _env_file=None,
        refresh_cookie_samesite="none",
        refresh_cookie_secure=True,
    )
    assert valid.refresh_cookie_samesite == "none"
    assert valid.refresh_cookie_secure is True


@pytest.mark.api
@pytest.mark.asyncio
async def test_startup_warns_on_default_or_short_auth_secrets(tmp_path) -> None:
    import logging

    from fastapi.testclient import TestClient

    from domainsmanager_api.main import create_app
    from domainsmanager_persistence.db import run_migrations
    from tests.database import sqlite_database

    database = tmp_path / "weak-secrets.db"
    await run_migrations(sqlite_database(database))

    captured: list[logging.LogRecord] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record)

    handler = CaptureHandler()
    bootstrap_logger = logging.getLogger("domainsmanager.bootstrap")
    bootstrap_logger.addHandler(handler)
    try:
        weak_settings = Settings(
            _env_file=None,
            database_type="sqlite",
            database_path=str(database),
            jwt_secret_key="replace-me",
            refresh_token_pepper="short-pepper",
            bootstrap_admin_username="admin",
            bootstrap_admin_password="password123",
        )
        with TestClient(create_app(weak_settings)):
            pass
        messages = [r.getMessage() for r in captured if r.levelno == logging.WARNING]
        assert any("DOMAINSMANAGER_JWT_SECRET_KEY" in m for m in messages)
        assert any("DOMAINSMANAGER_REFRESH_TOKEN_PEPPER" in m for m in messages)

        captured.clear()
        strong_settings = Settings(
            _env_file=None,
            database_type="sqlite",
            database_path=str(database),
            jwt_secret_key="a" * 32,
            refresh_token_pepper="b" * 32,
        )
        with TestClient(create_app(strong_settings)):
            pass
        assert [r.getMessage() for r in captured if r.levelno == logging.WARNING] == []

        # SameSite=Strict 与未迁移数据库均应在启动日志输出 WARNING 提醒。
        strict_settings = Settings(
            _env_file=None,
            database_type="sqlite",
            database_path=str(tmp_path / "unmigrated.db"),
            jwt_secret_key="a" * 32,
            refresh_token_pepper="b" * 32,
            refresh_cookie_samesite="strict",
        )
        # 跳过空库默认管理员建号（表不存在会报错），仅验证 lifespan 早期诊断警告逻辑。
        from unittest.mock import AsyncMock, Mock

        from domainsmanager_api.resources import Resources

        fake_resources = Mock(spec=Resources)
        fake_resources.database_ready = AsyncMock(return_value=False)
        fake_resources.rate_limiter = Mock(start=AsyncMock(), close=AsyncMock())
        fake_resources.reload_global_policies = AsyncMock()
        fake_resources.auth = Mock(bootstrap_default_admin=AsyncMock(return_value=None))
        fake_resources.close = AsyncMock()
        with TestClient(
            create_app(strict_settings, resource_factory=lambda _: fake_resources)
        ):
            pass
        diag_messages = [
            r.getMessage() for r in captured if r.levelno == logging.WARNING
        ]
        assert any("SAMESITE=strict" in m for m in diag_messages)
        assert any("domainsmanager-migrate" in m for m in diag_messages)
    finally:
        bootstrap_logger.removeHandler(handler)


@pytest.mark.api
@pytest.mark.asyncio
async def test_admin_dns_upstreams_setting_validation_and_live_reload(
    tmp_path,
) -> None:
    from unittest.mock import Mock

    from tests.api.test_tasks import make_client

    client = await make_client(tmp_path)
    with client:
        login = client.post(
            "/api/v1/auth/login",
            data={"username": "task-admin", "password": "123456"},
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        resources = client.app.state.resources
        spy = Mock(wraps=resources.lookup.configure_dns_upstreams)
        resources.lookup.configure_dns_upstreams = spy

        listing = client.get("/api/v1/admin/settings", headers=headers)
        assert listing.status_code == 200
        item = next(x for x in listing.json() if x["key"] == "dns_upstreams")
        assert item["value"] == ""
        assert item["editor"] == "textarea"

        value = "https://1.1.1.1/dns-query\ntls://dns.google\nudp://9.9.9.9"
        updated = client.put(
            "/api/v1/admin/settings/dns_upstreams",
            json={"value": value},
            headers={**headers, "If-Match": str(item["version"])},
        )
        assert updated.status_code == 200
        assert updated.json()["value"] == value
        assert resources.policies.dns_upstreams == value
        spy.assert_called_with(value)

        invalid = client.put(
            "/api/v1/admin/settings/dns_upstreams",
            json={"value": "1.1.1.1"},
            headers={**headers, "If-Match": str(updated.json()["version"])},
        )
        assert invalid.status_code == 422

        cleared = client.put(
            "/api/v1/admin/settings/dns_upstreams",
            json={"value": ""},
            headers={**headers, "If-Match": str(updated.json()["version"])},
        )
        assert cleared.status_code == 200
        assert cleared.json()["value"] == ""
        assert resources.policies.dns_upstreams == ""
        spy.assert_called_with("")
