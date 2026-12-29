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

        https_proxy = client.put(
            "/api/v1/admin/settings/webhook_proxy_url",
            json={"value": "https://proxy.example.test:443"},
            headers={**headers, "If-Match": "1"},
        )
        assert https_proxy.status_code == 200

        invalid = client.put(
            "/api/v1/admin/settings/webhook_proxy_url",
            json={"value": "ftp://proxy.example.test:21"},
            headers={**headers, "If-Match": "2"},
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


@pytest.mark.asyncio
@pytest.mark.api
async def test_domain_check_raw_response_persists_and_enforces_owner_scope(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime, timedelta
    from uuid import UUID

    from sqlalchemy import update

    from domainsmanager_lookup._internal.models.registry import RegistryEndpoint
    from domainsmanager_lookup._internal.models.response import RawLookupResponse
    from domainsmanager_persistence.models import DomainCheck

    rdap_body = (
        '{"objectClassName":"domain","ldhName":"raw-rdap.org",'
        '"status":["client transfer prohibited"],'
        '"events":[{"eventAction":"registration","eventDate":"2023-10-26T00:00:00Z"},'
        '{"eventAction":"expiration","eventDate":"2027-10-26T00:00:00Z"}],'
        '"nameservers":[{"ldhName":"ns1.example.org"}]}'
    )
    whois_body = (
        "Domain Name: raw-whois.cn\n"
        "Sponsoring Registrar: Example Registrar, Inc.\n"
        "Registration Time: 2023-01-01 00:00:00\n"
        "Expiration Time: 2028-01-01 00:00:00\n"
        "Name Server: ns1.example.cn\n"
    )

    class StubEndpointProvider:
        async def discover(self, domain) -> RegistryEndpoint:
            now = datetime.now(UTC)
            if domain.tld == "org":
                return RegistryEndpoint(
                    key=domain.public_suffix,
                    tld=domain.tld,
                    rdap_urls=["https://rdap.example.test/rdap/"],
                    whois_server=None,
                    fetched_at=now,
                    expires_at=now + timedelta(hours=6),
                )
            return RegistryEndpoint(
                key=domain.public_suffix,
                tld=domain.tld,
                rdap_urls=[],
                whois_server="whois.example.test",
                fetched_at=now,
                expires_at=now + timedelta(hours=6),
            )

    class StubRdapClient:
        async def query(self, domain, endpoint) -> RawLookupResponse:
            now = datetime.now(UTC)
            return RawLookupResponse(
                domain=domain.registrable_domain,
                protocol="rdap",
                endpoint=f"{endpoint.rdap_urls[0].rstrip('/')}/domain/{domain.registrable_domain}",
                body=rdap_body,
                status_code=200,
                content_type="application/rdap+json",
                fetched_at=now,
                expires_at=now + timedelta(hours=6),
                rdap_role="registry",
            )

    class StubWhoisClient:
        async def query(self, domain, endpoint) -> RawLookupResponse:
            now = datetime.now(UTC)
            return RawLookupResponse(
                domain=domain.registrable_domain,
                protocol="whois",
                endpoint=endpoint.whois_server or "whois.example.test",
                body=whois_body,
                content_type="text/plain",
                fetched_at=now,
                expires_at=now + timedelta(hours=6),
            )

    client = await make_client(tmp_path)
    with client:
        resources = client.app.state.resources
        lookup_service = resources.lookup._service
        lookup_service._endpoint_provider = StubEndpointProvider()
        lookup_service._clients = {
            "rdap": StubRdapClient(),
            "whois": StubWhoisClient(),
        }
        lookup_service._dns_client = None

        owner = user_headers(client, "raw-owner")
        other = user_headers(client, "raw-other")

        rdap_domain = client.post(
            "/api/v1/domains",
            json={"name": "raw-rdap.org", "monitor_enabled": True},
            headers=owner,
        ).json()["domain"]
        whois_domain = client.post(
            "/api/v1/domains",
            json={"name": "raw-whois.cn", "monitor_enabled": True},
            headers=owner,
        ).json()["domain"]

        assert await resources.tasks.run_once("worker-1") is True
        assert await resources.tasks.run_once("worker-1") is True

        rdap_checks = client.get(
            f"/api/v1/domains/{rdap_domain['id']}/checks", headers=owner
        ).json()["items"]
        assert len(rdap_checks) == 1
        rdap_check = rdap_checks[0]
        assert rdap_check["has_raw_response"] is True
        assert "body" not in rdap_check

        rdap_raw = client.get(
            f"/api/v1/domains/{rdap_domain['id']}/checks/{rdap_check['id']}/raw-response",
            headers=owner,
        )
        assert rdap_raw.status_code == 200
        assert rdap_raw.headers["Cache-Control"] == "private, max-age=300"
        assert rdap_raw.json()["protocol"] == "rdap"
        assert (
            rdap_raw.json()["endpoint"]
            == "https://rdap.example.test/rdap/domain/raw-rdap.org"
        )
        assert rdap_raw.json()["status_code"] == 200
        assert rdap_raw.json()["content_type"] == "application/rdap+json"
        assert rdap_raw.json()["body"] == rdap_body

        # 跨用户访问必须隔离为 404。
        forbidden = client.get(
            f"/api/v1/domains/{rdap_domain['id']}/checks/{rdap_check['id']}/raw-response",
            headers=other,
        )
        assert forbidden.status_code == 404

        whois_checks = client.get(
            f"/api/v1/domains/{whois_domain['id']}/checks", headers=owner
        ).json()["items"]
        assert len(whois_checks) == 1
        whois_check = whois_checks[0]
        assert whois_check["outcome"] == "success"
        assert whois_check["has_raw_response"] is True

        whois_raw = client.get(
            f"/api/v1/domains/{whois_domain['id']}/checks/{whois_check['id']}/raw-response",
            headers=owner,
        )
        assert whois_raw.status_code == 200
        assert whois_raw.json()["protocol"] == "whois"
        assert whois_raw.json()["endpoint"] == "whois.example.test"
        assert whois_raw.json()["body"] == whois_body

        # 模拟历史存量检查记录（未关联 lookup_record_id），应返回明确的业务错误码。
        async with resources.sessions() as session, session.begin():
            await session.execute(
                update(DomainCheck)
                .where(DomainCheck.id == UUID(whois_check["id"]))
                .values(lookup_record_id=None)
            )
        legacy_check = client.get(
            f"/api/v1/domains/{whois_domain['id']}/checks/{whois_check['id']}",
            headers=owner,
        ).json()
        assert legacy_check["has_raw_response"] is False
        unavailable = client.get(
            f"/api/v1/domains/{whois_domain['id']}/checks/{whois_check['id']}/raw-response",
            headers=owner,
        )
        assert unavailable.status_code == 404
        assert unavailable.json()["code"] == "raw_response_unavailable"
