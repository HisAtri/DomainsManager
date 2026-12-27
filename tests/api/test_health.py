import asyncio
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from domainsmanager_api.main import create_app
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import run_migrations
from tests.database import sqlite_database


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    database = tmp_path / "api.db"
    asyncio.run(run_migrations(sqlite_database(database)))
    settings = Settings(
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
        migrate_on_startup=True,
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.mark.api
def test_live_returns_request_id(client: TestClient) -> None:
    response = client.get(
        "/health/live",
        headers={"X-Request-ID": "request-1234"},
    )

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["X-Request-ID"] == "request-1234"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"


def test_access_log_is_structured_and_excludes_request_secrets(
    client: TestClient,
    caplog,
) -> None:
    with caplog.at_level(logging.INFO, logger="domainsmanager.access"):
        response = client.get(
            "/health/live?token=query-secret",
            headers={
                "Authorization": "Bearer header-secret",
                "Cookie": "session=cookie-secret",
                "X-Request-ID": "request-access-log",
            },
        )

    record = next(
        item for item in caplog.records if item.name == "domainsmanager.access"
    )
    event = json.loads(record.message)
    assert event == {
        "event": "http_request",
        "request_id": "request-access-log",
        "method": "GET",
        "path": "/health/live",
        "status_code": response.status_code,
        "duration_ms": event["duration_ms"],
    }
    assert event["duration_ms"] >= 0
    assert "query-secret" not in record.message
    assert "header-secret" not in record.message
    assert "cookie-secret" not in record.message


@pytest.mark.api
def test_live_replaces_invalid_request_id(client: TestClient) -> None:
    response = client.get("/health/live", headers={"X-Request-ID": "bad"})

    assert response.status_code == 200
    assert len(response.headers["X-Request-ID"]) == 32


@pytest.mark.api
def test_missing_and_unsupported_routes_return_uniform_errors(
    client: TestClient,
) -> None:
    missing = client.get("/not-a-route", headers={"X-Request-ID": "request-4040"})
    assert missing.status_code == 503
    assert missing.json() == {
        "code": "frontend_unavailable",
        "message": "Bundled frontend assets are unavailable; install a release wheel built with the frontend assets.",
        "request_id": "request-4040",
    }

    method_not_allowed = client.post(
        "/health/live", headers={"X-Request-ID": "request-4050"}
    )
    assert method_not_allowed.status_code == 405
    assert method_not_allowed.json() == {
        "code": "http_error",
        "message": "Method Not Allowed",
        "request_id": "request-4050",
    }
    assert method_not_allowed.headers["Allow"] == "GET"


@pytest.mark.api
def test_ready_checks_database(client: TestClient) -> None:
    response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.api
def test_ready_returns_uniform_error_when_database_is_unavailable() -> None:
    resources = SimpleNamespace(
        database_ready=AsyncMock(return_value=False),
        close=AsyncMock(),
    )
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=":memory:",
    )

    with TestClient(
        create_app(settings, resource_factory=lambda _: resources)
    ) as test_client:
        response = test_client.get(
            "/health/ready",
            headers={"X-Request-ID": "request-5678"},
        )

    assert response.status_code == 503
    assert response.json() == {
        "code": "service_unavailable",
        "message": "Database is unavailable",
        "request_id": "request-5678",
    }
    resources.close.assert_awaited_once()


@pytest.mark.api
def test_startup_migrates_an_empty_sqlite_database(tmp_path: Path) -> None:
    database = tmp_path / "fresh.db"
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
        migrate_on_startup=True,
    )

    with TestClient(create_app(settings)) as test_client:
        response = test_client.get("/health/ready")
    assert response.status_code == 200


@pytest.mark.api
def test_ready_caches_alembic_heads_and_checks_rate_limiter_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import domainsmanager_api.resources as resources_module
    from domainsmanager_api.rate_limit import RateLimitBackendUnavailableError

    database = tmp_path / "ready-cache.db"
    asyncio.run(run_migrations(sqlite_database(database)))
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    calls = 0
    original = resources_module.ScriptDirectory.from_config

    def counted_from_config(config):
        nonlocal calls
        calls += 1
        return original(config)

    monkeypatch.setattr(
        resources_module.ScriptDirectory, "from_config", counted_from_config
    )

    with TestClient(create_app(settings)) as test_client:
        assert test_client.get("/health/ready").status_code == 200
        assert test_client.get("/health/ready").status_code == 200
        assert calls == 1

        # 模拟 Redis 限流存储运行期宕机：/health/ready 应返回 503，且限流路径返回 503 而非 500。
        test_client.app.state.resources.rate_limiter.is_ready = AsyncMock(
            return_value=False
        )
        unhealthy = test_client.get(
            "/health/ready", headers={"X-Request-ID": "request-redis-down"}
        )
        assert unhealthy.status_code == 503
        assert unhealthy.json() == {
            "code": "service_unavailable",
            "message": "Rate limit store is unavailable",
            "request_id": "request-redis-down",
        }

        test_client.app.state.resources.rate_limiter.consume = AsyncMock(
            side_effect=RateLimitBackendUnavailableError("redis down")
        )
        login_res = test_client.post(
            "/api/v1/auth/login",
            data={"username": "admin", "password": "wrong"},
            headers={"X-Request-ID": "request-login-503"},
        )
        assert login_res.status_code == 503
        assert login_res.json() == {
            "code": "service_unavailable",
            "message": "Rate limit store is unavailable",
            "request_id": "request-login-503",
        }

        # 模拟一体化模式下后台协程崩溃尚未恢复：/health/ready 应返回 503。
        test_client.app.state.resources.rate_limiter.is_ready = AsyncMock(
            return_value=True
        )
        test_client.app.state.resources.background_health["worker"] = False
        bg_down = test_client.get(
            "/health/ready", headers={"X-Request-ID": "request-worker-down"}
        )
        assert bg_down.status_code == 503
        assert bg_down.json() == {
            "code": "service_unavailable",
            "message": "Background component is unavailable",
            "request_id": "request-worker-down",
        }
        test_client.app.state.resources.background_health["worker"] = True
        assert test_client.get("/health/ready").status_code == 200
