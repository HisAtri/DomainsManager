from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from domainsmanager_api.main import create_app
from domainsmanager_api.rate_limit import (
    MemoryRateLimitStore,
    RateLimitConfigurationError,
)
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import run_migrations
from tests.database import seed_global_settings, sqlite_database


async def make_client(tmp_path: Path, **overrides: object) -> TestClient:
    from domainsmanager_api.runtime_policies import RuntimePolicies

    database = tmp_path / "rate-limit-api.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    policy_keys = set(RuntimePolicies.model_fields)
    policy_overrides = {k: v for k, v in overrides.items() if k in policy_keys}
    settings_overrides = {k: v for k, v in overrides.items() if k not in policy_keys}
    await seed_global_settings(db_config, registration_enabled=True, **policy_overrides)
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
        bootstrap_admin_username="admin",
        bootstrap_admin_password="123456",
        **settings_overrides,
    )
    return TestClient(create_app(settings))


def register(client: TestClient, username: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/register", json={"username": username, "password": "123456"}
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['tokens']['access_token']}"}


def login(client: TestClient, username: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login", data={"username": username, "password": "123456"}
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['tokens']['access_token']}"}


@pytest.mark.asyncio
@pytest.mark.api
async def test_memory_store_isolates_policies_and_subjects() -> None:
    store = MemoryRateLimitStore()
    assert (await store.consume("first", "normal", "one", 1, 60))[0]
    assert not (await store.consume("first", "normal", "one", 1, 60))[0]
    assert (await store.consume("second", "normal", "one", 1, 60))[0]
    assert (await store.consume("first", "expensive", "one", 1, 60))[0]


@pytest.mark.asyncio
@pytest.mark.api
async def test_authenticated_requests_use_normal_and_expensive_policies(
    tmp_path: Path,
) -> None:
    client = await make_client(
        tmp_path,
        normal_rate_limit_attempts=2,
        expensive_rate_limit_attempts=2,
    )
    with client:
        first = register(client, "first-rate-user")
        second = register(client, "second-rate-user")

        assert client.get("/api/v1/domains", headers=first).status_code == 200
        assert client.get("/api/v1/domains", headers=first).status_code == 200
        limited = client.get(
            "/api/v1/domains", headers={**first, "X-Request-ID": "normal-limit-01"}
        )
        assert limited.status_code == 429
        assert limited.json() == {
            "code": "rate_limited",
            "message": "Too many requests",
            "request_id": "normal-limit-01",
        }
        assert limited.headers["Cache-Control"] == "no-store"
        assert limited.headers["Retry-After"]
        assert client.get("/api/v1/domains", headers=second).status_code == 200

        created = client.post(
            "/api/v1/domains",
            json={"name": "example.com", "monitor_enabled": False},
            headers=first,
        )
        assert created.status_code == 201
        domain_id = created.json()["domain"]["id"]
        refreshed = client.post(
            f"/api/v1/domains/{domain_id}/refresh",
            json={"force_refresh": False},
            headers={**first, "Idempotency-Key": "manual-refresh-001"},
        )
        assert refreshed.status_code == 202
        expensive_limited = client.post(
            "/api/v1/domains",
            json={"name": "example.org", "monitor_enabled": False},
            headers=first,
        )
        assert expensive_limited.status_code == 429


@pytest.mark.asyncio
@pytest.mark.api
async def test_administrator_can_update_rate_limit_policy(tmp_path: Path) -> None:
    client = await make_client(tmp_path, normal_rate_limit_attempts=3)
    with client:
        admin = login(client, "admin")
        settings = client.get("/api/v1/admin/settings", headers=admin)
        assert settings.status_code == 200
        normal = next(
            item
            for item in settings.json()
            if item["key"] == "normal_rate_limit_attempts"
        )
        updated = client.put(
            "/api/v1/admin/settings/normal_rate_limit_attempts",
            json={"value": 1},
            headers={**admin, "If-Match": str(normal["version"])},
        )
        assert updated.status_code == 200
        assert client.get("/api/v1/domains", headers=admin).status_code == 200
        assert client.get("/api/v1/domains", headers=admin).status_code == 429


@pytest.mark.asyncio
@pytest.mark.api
async def test_redis_backend_requires_its_url_at_startup(tmp_path: Path) -> None:
    client = await make_client(tmp_path, rate_limit_backend="redis")
    with pytest.raises(RateLimitConfigurationError, match="REDIS_URL"), client:
        pass


@pytest.mark.asyncio
@pytest.mark.api
async def test_unauthenticated_auth_and_anti_bot_endpoints_are_rate_limited(
    tmp_path: Path,
) -> None:
    """默认关闭匿名 IP 限流时，登录按用户名、刷新按令牌隔离，匿名挑战与注册不按直连 IP 误伤。"""
    client = await make_client(
        tmp_path,
        normal_rate_limit_attempts=2,
        expensive_rate_limit_attempts=2,
    )
    with client:
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "Admin", "password": "wrong"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "admin", "password": "wrong"},
            ).status_code
            == 401
        )
        limited_login = client.post(
            "/api/v1/auth/login",
            data={"username": "admin", "password": "wrong"},
        )
        assert limited_login.status_code == 429
        assert limited_login.headers["Retry-After"]
        assert limited_login.headers["Cache-Control"] == "no-store"

        # 不同用户名不受同一出口 IP 的登录限流影响。
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "other-user", "password": "wrong"},
            ).status_code
            == 401
        )

        # 默认不对匿名挑战签发与注册施加直连 IP 限流（登录图形验证码在无 IP 限流且关闭全局反机器人时按需可用）。
        for _ in range(3):
            assert (
                client.get("/api/v1/anti-bot/captcha?operation=login").status_code
                == 200
            )
        for index in range(3):
            assert (
                client.post(
                    "/api/v1/auth/register",
                    json={"username": f"open-reg-{index}", "password": "123456"},
                ).status_code
                == 201
            )

        # 刷新接口默认按 Refresh Cookie 摘要限流，不同令牌互不影响。
        for _ in range(2):
            assert (
                client.post(
                    "/api/v1/auth/token/refresh",
                    cookies={"domainsmanager_refresh": "token-alpha"},
                ).status_code
                == 401
            )
        assert (
            client.post(
                "/api/v1/auth/token/refresh",
                cookies={"domainsmanager_refresh": "token-alpha"},
            ).status_code
            == 429
        )
        assert (
            client.post(
                "/api/v1/auth/token/refresh",
                cookies={"domainsmanager_refresh": "token-beta"},
            ).status_code
            == 401
        )


@pytest.mark.asyncio
@pytest.mark.api
async def test_opt_in_x_real_ip_anonymous_rate_limiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """显式开启后仅依据规范化 X-Real-IP 对匿名入口限流，缺失时放行并节流告警。"""
    import logging

    import httpx
    from altcha import Challenge, Payload, solve_challenge

    import domainsmanager_api.rate_limit as rate_limit_module

    monkeypatch.setattr(rate_limit_module, "_last_missing_ip_warning_at", float("-inf"))

    verify_calls = 0

    async def siteverify(_client, _url: str, *, data: dict[str, str]):
        nonlocal verify_calls
        verify_calls += 1
        assert "remoteip" not in data
        return httpx.Response(200, json={"success": False, "action": "login"})

    monkeypatch.setattr(httpx.AsyncClient, "post", siteverify)

    client = await make_client(
        tmp_path,
        normal_rate_limit_attempts=2,
        expensive_rate_limit_attempts=2,
        anonymous_ip_rate_limit_enabled=True,
        anti_bot_mode="turnstile",
        pow_mode="pbkdf2_sha256",
        pow_difficulty="easy",
        turnstile_site_key="site-key",
        turnstile_secret_key="secret-key",
    )

    def next_pow(operation: str, real_ip: str) -> str:
        challenge_response = client.get(
            f"/api/v1/anti-bot/pow?operation={operation}",
            headers={"X-Real-IP": real_ip},
        )
        assert challenge_response.status_code == 200
        challenge = Challenge.from_dict(challenge_response.json())
        solution = solve_challenge(challenge)
        assert solution is not None
        return Payload(challenge, solution).to_base64()

    with client:
        # 同一 X-Real-IP 下随机更换用户名仍共享桶，且第 3 次在调用 PoW/siteverify 前被 429 拦截。
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "u1", "password": "wrong", "turnstile_token": "t1"},
                headers={
                    "X-Real-IP": "198.51.100.10",
                    "X-Forwarded-For": "203.0.113.1",
                    "X-PoW-Payload": next_pow("login", "198.51.100.10"),
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "u2", "password": "wrong", "turnstile_token": "t2"},
                headers={
                    "X-Real-IP": "198.51.100.10",
                    "X-Forwarded-For": "203.0.113.2",
                    "X-PoW-Payload": next_pow("login", "198.51.100.10"),
                },
            ).status_code
            == 422
        )
        limited_login = client.post(
            "/api/v1/auth/login",
            data={"username": "u3", "password": "wrong", "turnstile_token": "t3"},
            headers={"X-Real-IP": "198.51.100.10", "X-Forwarded-For": "203.0.113.3"},
        )
        assert limited_login.status_code == 429
        assert verify_calls == 2

        # 不同 X-Real-IP 独立计数。
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "u4", "password": "wrong", "turnstile_token": "t4"},
                headers={
                    "X-Real-IP": "198.51.100.11",
                    "X-PoW-Payload": next_pow("login", "198.51.100.11"),
                },
            ).status_code
            == 422
        )
        assert verify_calls == 3

        # 缺失 X-Real-IP 时不回退 X-Forwarded-For，放行不做限流并输出节流 WARNING 日志。
        captured: list[logging.LogRecord] = []

        class CaptureHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                captured.append(record)

        handler = CaptureHandler()
        rl_logger = logging.getLogger("domainsmanager.rate_limit")
        rl_logger.addHandler(handler)
        try:
            for index in range(3):
                assert (
                    client.post(
                        "/api/v1/auth/register",
                        json={"username": f"miss-{index}", "password": "123456"},
                        headers={"X-Forwarded-For": f"203.0.113.{10 + index}"},
                    ).status_code
                    == 422
                )
        finally:
            rl_logger.removeHandler(handler)
        missing_warnings = [
            record
            for record in captured
            if record.levelno == logging.WARNING and "X-Real-IP" in record.getMessage()
        ]
        assert len(missing_warnings) == 1

        # IPv6 地址规范化后共享同一限流桶。
        assert (
            client.get(
                "/api/v1/anti-bot/captcha?operation=login",
                headers={"X-Real-IP": "2001:0db8::1"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/v1/anti-bot/captcha?operation=login",
                headers={"X-Real-IP": "2001:db8::1"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/v1/anti-bot/captcha?operation=login",
                headers={"X-Real-IP": "2001:0db8:0000::1"},
            ).status_code
            == 429
        )

        # OAuth 授权入口同样按 X-Real-IP 执行限流。
        for _ in range(2):
            assert (
                client.get(
                    "/api/v1/auth/oauth2/github/authorize",
                    headers={"X-Real-IP": "198.51.100.20"},
                ).status_code
                == 404
            )
        assert (
            client.get(
                "/api/v1/auth/oauth2/github/authorize",
                headers={"X-Real-IP": "198.51.100.20"},
            ).status_code
            == 429
        )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_memory_store_preserves_long_window_during_short_window_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import domainsmanager_api.rate_limit as rate_limit_module

    now = 1000.0
    monkeypatch.setattr(rate_limit_module, "monotonic", lambda: now)
    store = MemoryRateLimitStore()

    assert (await store.consume("user-1", "expensive", "rev", 1, 3600))[0]
    assert not (await store.consume("user-1", "expensive", "rev", 1, 3600))[0]

    # 70 秒后短窗口触发清理，但 3600 秒的长窗口计数不能被提前清除。
    now = 1070.0
    assert (await store.consume("user-2", "normal", "rev", 5, 60))[0]
    assert not (await store.consume("user-1", "expensive", "rev", 1, 3600))[0]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_memory_store_double_window_replay_cache_rotates_and_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import domainsmanager_api.rate_limit as rate_limit_module

    now = 1000.0
    monkeypatch.setattr(rate_limit_module, "monotonic", lambda: now)
    store = MemoryRateLimitStore()

    first_id = "a" * 32
    second_id = "b" * 32
    assert await store.consume_once("pow", first_id, 300) is True
    assert await store.consume_once("pow", first_id, 300) is False

    # 跨过第一个窗口边界后，first_id 滚入 previous 桶，依然严格阻止重放。
    now = 1300.0
    assert await store.consume_once("pow", first_id, 300) is False
    assert await store.consume_once("pow", second_id, 300) is True
    assert await store.consume_once("pow", second_id, 300) is False

    # 再次轮换后，first_id 随旧桶整体 O(1) 丢弃，而 second_id 仍在 previous 桶受保护。
    now = 1600.0
    assert await store.consume_once("pow", second_id, 300) is False
    assert await store.consume_once("pow", first_id, 300) is True

    # 超过两个窗口无访问时，双桶同时清空。
    now = 2300.0
    assert await store.consume_once("pow", first_id, 300) is True
    assert await store.consume_once("pow", second_id, 300) is True


@pytest.mark.asyncio
@pytest.mark.unit
async def test_memory_store_replay_bucket_caps_growth() -> None:
    store = MemoryRateLimitStore(max_entries=2)
    assert await store.consume_once("pow", "1" * 32, 300) is True
    assert await store.consume_once("pow", "2" * 32, 300) is True
    # 超出容量上限时触发轮换，新键可写入且内存集合保持有界。
    assert await store.consume_once("pow", "3" * 32, 300) is True
    assert await store.consume_once("pow", "3" * 32, 300) is False
    assert len(store._replay_buckets["pow"].current) <= 2
