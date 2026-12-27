from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from domainsmanager_api.main import create_app
from domainsmanager_api.notifier import delivery_settings
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import run_migrations
from tests.database import seed_global_settings, sqlite_database


async def make_client(tmp_path: Path) -> TestClient:
    database = tmp_path / "tasks-api.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(db_config, registration_enabled=True)
    return TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(database),
                jwt_secret_key="x",
                refresh_token_pepper="y",
                bootstrap_admin_username="task-admin",
                bootstrap_admin_password="123456",
            )
        )
    )


def user_headers(client: TestClient, username: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "123456"},
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['tokens']['access_token']}"}


@pytest.mark.asyncio
@pytest.mark.api
async def test_refresh_task_is_idempotent_and_owner_scoped(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        first = user_headers(client, "task-owner")
        second = user_headers(client, "task-other")
        domain = client.post(
            "/api/v1/domains", json={"name": "example.com"}, headers=first
        ).json()["domain"]
        key = "request-key-1234"
        queued = client.post(
            f"/api/v1/domains/{domain['id']}/refresh",
            json={"force_refresh": False},
            headers={**first, "Idempotency-Key": key},
        )
        assert queued.status_code == 202
        assert queued.headers["Location"].endswith(
            f"/api/v1/tasks/{queued.json()['id']}"
        )
        assert queued.json()["status"] == "queued"

        repeated = client.post(
            f"/api/v1/domains/{domain['id']}/refresh",
            json={"force_refresh": False},
            headers={**first, "Idempotency-Key": key},
        )
        assert repeated.status_code == 202
        assert repeated.json()["id"] == queued.json()["id"]

        conflicting = client.post(
            f"/api/v1/domains/{domain['id']}/refresh",
            json={"force_refresh": True},
            headers={**first, "Idempotency-Key": key},
        )
        assert conflicting.status_code == 409
        assert conflicting.json()["code"] == "idempotency_conflict"

        task = client.get(f"/api/v1/tasks/{queued.json()['id']}", headers=first)
        assert task.status_code == 200
        assert task.headers["Retry-After"] == "2"
        assert (
            client.get(
                f"/api/v1/tasks/{queued.json()['id']}", headers=second
            ).status_code
            == 404
        )
        checks = client.get(f"/api/v1/domains/{domain['id']}/checks", headers=first)
        assert checks.status_code == 200
        assert checks.json()["items"] == []
        task_list = client.get("/api/v1/tasks?page=1&page_size=10", headers=first)
        assert task_list.status_code == 200
        assert task_list.json()["total"] == 1
        assert {item["domain_name"] for item in task_list.json()["items"]} == {
            "example.com"
        }
        assert {item["status"] for item in task_list.json()["items"]} == {"queued"}
        assert all(item["result"] is None for item in task_list.json()["items"])


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_can_override_successful_refresh_ttl(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        login = client.post(
            "/api/v1/auth/login",
            data={"username": "task-admin", "password": "123456"},
        )
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        assert (
            client.get("/api/v1/admin/settings/refresh-policy", headers=headers).json()[
                "successful_refresh_ttl_seconds"
            ]
            == 1800
        )
        updated = client.patch(
            "/api/v1/admin/settings/refresh-policy",
            json={"successful_refresh_ttl_seconds": 3600},
            headers=headers,
        )
        assert updated.status_code == 200
        assert updated.json()["successful_refresh_ttl_seconds"] == 3600
        settings = client.get("/api/v1/admin/settings", headers=headers)
        assert settings.status_code == 200
        assert all(item["live"] is True for item in settings.json())
        refresh_setting = next(
            item
            for item in settings.json()
            if item["key"] == "successful_refresh_ttl_seconds"
        )
        assert refresh_setting["version"] == 1
        conflict = client.put(
            "/api/v1/admin/settings/successful_refresh_ttl_seconds",
            json={"value": 7200},
            headers={**headers, "If-Match": "0"},
        )
        assert conflict.status_code == 409
        updated_setting = client.put(
            "/api/v1/admin/settings/successful_refresh_ttl_seconds",
            json={"value": 7200},
            headers={**headers, "If-Match": "1"},
        )
        assert updated_setting.status_code == 200
        assert updated_setting.json()["version"] == 2
        assert (
            client.get("/api/v1/admin/settings/refresh-policy", headers=headers).json()[
                "successful_refresh_ttl_seconds"
            ]
            == 7200
        )


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_stores_smtp_password_as_plaintext_and_returns_it(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        login = client.post(
            "/api/v1/auth/login",
            data={"username": "task-admin", "password": "123456"},
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        password = client.put(
            "/api/v1/admin/settings/smtp_password",
            json={"value": "smtp-test-password"},
            headers={**headers, "If-Match": "0"},
        )
        assert password.status_code == 200
        assert password.json()["value"] == "smtp-test-password"
        assert password.json()["configured"] is True
        listed = client.get("/api/v1/admin/settings", headers=headers)
        assert listed.status_code == 200
        assert "smtp-test-password" in listed.text
        resources = client.app.state.resources
        effective = await delivery_settings(resources.sessions)
        assert effective.smtp_password == "smtp-test-password"


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_webhook_proxy_is_plaintext_visible_and_validated(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        login = client.post(
            "/api/v1/auth/login",
            data={"username": "task-admin", "password": "123456"},
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        proxy = "socks5://proxy-user:proxy-pass@proxy.example.test:1080"
        updated = client.put(
            "/api/v1/admin/settings/webhook_proxy_url",
            json={"value": proxy},
            headers={**headers, "If-Match": "0"},
        )
        assert updated.status_code == 200
        assert updated.json()["value"] == proxy
        assert proxy in client.get("/api/v1/admin/settings", headers=headers).text
        resources = client.app.state.resources
        effective = await delivery_settings(resources.sessions)
        assert effective.webhook_proxy_url == proxy

        invalid = client.put(
            "/api/v1/admin/settings/webhook_proxy_url",
            json={"value": "https://proxy.example.test:443"},
            headers={**headers, "If-Match": "1"},
        )
        assert invalid.status_code == 422


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_settings_allow_business_values_but_reject_invalid_combinations(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        login = client.post(
            "/api/v1/auth/login",
            data={"username": "task-admin", "password": "123456"},
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        max_interval = client.put(
            "/api/v1/admin/settings/check_interval_seconds",
            json={"value": 2_592_000},
            headers={**headers, "If-Match": "0"},
        )
        assert max_interval.status_code == 200
        assert max_interval.json()["maximum"] == 2_592_000
        assert (
            client.put(
                "/api/v1/admin/settings/check_interval_seconds",
                json={"value": 3_000_000},
                headers={**headers, "If-Match": "1"},
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/v1/admin/settings/worker_poll_interval_seconds",
                json={"value": 0.001},
                headers={**headers, "If-Match": "0"},
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/v1/admin/settings/scheduler_batch_size",
                json={"value": 100_000},
                headers={**headers, "If-Match": "0"},
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/v1/admin/settings/task_lease_seconds",
                json={"value": 5},
                headers={**headers, "If-Match": "0"},
            ).status_code
            == 422
        )
        assert (
            client.put(
                "/api/v1/admin/settings/successful_refresh_ttl_seconds",
                json={"value": 0},
                headers={**headers, "If-Match": "0"},
            ).status_code
            == 200
        )
        base_delay = client.put(
            "/api/v1/admin/settings/task_retry_base_seconds",
            json={"value": 100},
            headers={**headers, "If-Match": "0"},
        )
        assert base_delay.status_code == 200
        invalid_cap = client.put(
            "/api/v1/admin/settings/task_retry_max_seconds",
            json={"value": 99},
            headers={**headers, "If-Match": "0"},
        )
        assert invalid_cap.status_code == 422


@pytest.mark.asyncio
@pytest.mark.api
async def test_soft_deleting_domain_with_queued_task_serializes_domain_deleted(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        login = client.post(
            "/api/v1/auth/login",
            data={"username": "task-admin", "password": "123456"},
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        created = client.post(
            "/api/v1/domains",
            json={"name": "queued-delete.com", "monitor_enabled": True},
            headers=headers,
        )
        assert created.status_code == 201
        domain_id = created.json()["domain"]["id"]
        listed_before = client.get("/api/v1/tasks", headers=headers)
        assert listed_before.status_code == 200
        task_id = listed_before.json()["items"][0]["id"]

        deleted = client.delete(f"/api/v1/domains/{domain_id}", headers=headers)
        assert deleted.status_code == 204

        listed_after = client.get("/api/v1/tasks", headers=headers)
        assert listed_after.status_code == 200
        assert listed_after.json()["items"][0]["result"]["code"] == "domain_deleted"

        single = client.get(f"/api/v1/tasks/{task_id}", headers=headers)
        assert single.status_code == 200
        assert single.json()["result"]["code"] == "domain_deleted"

        admin_single = client.get(f"/api/v1/admin/tasks/{task_id}", headers=headers)
        assert admin_single.status_code == 200
        assert admin_single.json()["result"]["code"] == "domain_deleted"


@pytest.mark.asyncio
@pytest.mark.api
async def test_domain_checks_accept_mixed_naive_and_aware_range_params(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        headers = user_headers(client, "checks-tz-user")
        domain = client.post(
            "/api/v1/domains",
            json={"name": "tz-example.com", "monitor_enabled": False},
            headers=headers,
        ).json()["domain"]
        valid = client.get(
            f"/api/v1/domains/{domain['id']}/checks",
            params={
                "checked_from": "2026-01-01T00:00:00",
                "checked_to": "2026-02-01T00:00:00Z",
            },
            headers=headers,
        )
        assert valid.status_code == 200
        inverted = client.get(
            f"/api/v1/domains/{domain['id']}/checks",
            params={
                "checked_from": "2026-03-01T00:00:00",
                "checked_to": "2026-02-01T00:00:00Z",
            },
            headers=headers,
        )
        assert inverted.status_code == 422
