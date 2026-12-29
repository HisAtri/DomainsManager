from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from domainsmanager_api.main import create_app
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import run_migrations
from domainsmanager_persistence.models import (
    DomainCheck,
    NotificationOutbox,
)
from tests.database import seed_global_settings, sqlite_database


@pytest.mark.asyncio
async def test_notification_rule_create_and_list(tmp_path: Path) -> None:
    database = tmp_path / "notifications.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(db_config, registration_enabled=True)
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    with TestClient(create_app(settings)) as client:
        registered = client.post(
            "/api/v1/auth/register", json={"username": "notifier", "password": "123456"}
        )
        headers = {
            "Authorization": f"Bearer {registered.json()['tokens']['access_token']}"
        }
        created = client.post(
            "/api/v1/notification-rules",
            json={
                "event_type": "domain.expiration_warning",
                "days_before": 30,
                "channel": "webhook",
                "webhook_url": "https://hooks.example.test/domain",
                "webhook_name": "Production alerts",
            },
            headers=headers,
        )
        assert created.status_code == 201
        assert created.json()["webhook_url"] == "https://hooks.example.test/domain"
        assert created.json()["webhook_name"] == "Production alerts"
        listed = client.get("/api/v1/notification-rules", headers=headers)
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()] == [created.json()["id"]]
        rule_id = created.json()["id"]
        updated = client.patch(
            f"/api/v1/notification-rules/{rule_id}",
            json={"enabled": False},
            headers=headers,
        )
        assert updated.status_code == 200
        assert updated.json()["enabled"] is False
        assert (
            client.get(
                f"/api/v1/notification-rules/{rule_id}", headers=headers
            ).status_code
            == 200
        )
        deleted = client.delete(
            f"/api/v1/notification-rules/{rule_id}", headers=headers
        )
        assert deleted.status_code == 204
        assert (
            client.get(
                f"/api/v1/notification-rules/{rule_id}", headers=headers
            ).status_code
            == 404
        )
        assert client.get("/api/v1/notification-rules", headers=headers).json() == []


@pytest.mark.asyncio
async def test_notification_delivery_history_is_owner_scoped(tmp_path: Path) -> None:
    database = tmp_path / "delivery-history.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(db_config, registration_enabled=True)
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    with TestClient(create_app(settings)) as client:
        registered = client.post(
            "/api/v1/auth/register", json={"username": "history", "password": "123456"}
        )
        headers = {
            "Authorization": f"Bearer {registered.json()['tokens']['access_token']}"
        }
        domain = client.post(
            "/api/v1/domains", json={"name": "example.com"}, headers=headers
        ).json()["domain"]
        rule = client.post(
            "/api/v1/notification-rules",
            json={"event_type": "domain.status_changed", "channel": "email"},
            headers=headers,
        ).json()
        from uuid import UUID, uuid4

        from domainsmanager_persistence.db import create_engine

        engine = create_engine(sqlite_database(database))
        now = datetime.now(UTC)
        try:
            async with engine.begin() as connection:
                check_id = uuid4()
                domain_id, rule_id = UUID(domain["id"]), UUID(rule["id"])
                await connection.execute(
                    DomainCheck.__table__.insert().values(
                        id=check_id,
                        managed_domain_id=domain_id,
                        checked_at=now,
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=now,
                    )
                )
                await connection.execute(
                    NotificationOutbox.__table__.insert().values(
                        id=uuid4(),
                        notification_rule_id=rule_id,
                        managed_domain_id=domain_id,
                        domain_check_id=check_id,
                        deduplication_key="history",
                        event_type="domain.status_changed",
                        payload={},
                        status="dead_letter",
                        attempt_count=2,
                        available_at=now,
                        last_error="Webhook endpoint returned 4**",
                        outcome="http_error",
                        response_status_code=404,
                        created_at=now,
                        updated_at=now,
                    )
                )
            response = client.get(
                "/api/v1/notification-rules/deliveries", headers=headers
            )
        finally:
            await engine.dispose()
        assert response.status_code == 200
        assert response.json()[0]["failure_reason"] == "Webhook endpoint returned 4**"
        assert response.json()[0]["outcome"] == "http_error"
        assert response.json()[0]["response_status"] == "4**"
        assert "response_status_code" not in response.json()[0]
        assert "webhook_url" not in response.json()[0]


@pytest.mark.asyncio
@pytest.mark.api
async def test_notification_rule_rejects_extra_fields_and_null_required_fields(
    tmp_path: Path,
) -> None:
    database = tmp_path / "notifications-validation.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(db_config, registration_enabled=True)
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    with TestClient(create_app(settings)) as client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": "rule-guard", "password": "123456"},
        )
        headers = {
            "Authorization": f"Bearer {registered.json()['tokens']['access_token']}"
        }
        assert (
            client.post(
                "/api/v1/notification-rules",
                json={
                    "event_type": "domain.status_changed",
                    "channel": "email",
                    "unknown_field": 1,
                },
                headers=headers,
            ).status_code
            == 422
        )
        created = client.post(
            "/api/v1/notification-rules",
            json={"event_type": "domain.status_changed", "channel": "email"},
            headers=headers,
        )
        assert created.status_code == 201
        rule_id = created.json()["id"]
        for payload in (
            {"enabled": None},
            {"event_type": None},
            {"channel": None},
            {"unknown_field": 1},
        ):
            assert (
                client.patch(
                    f"/api/v1/notification-rules/{rule_id}",
                    json=payload,
                    headers=headers,
                ).status_code
                == 422
            )


@pytest.mark.asyncio
@pytest.mark.api
async def test_notification_rule_list_filters_by_domain_id(tmp_path: Path) -> None:
    from uuid import uuid4

    database = tmp_path / "notifications-filter.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(db_config, registration_enabled=True)
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x" * 32,
        refresh_token_pepper="y" * 32,
    )
    with TestClient(create_app(settings)) as client:
        owner = client.post(
            "/api/v1/auth/register",
            json={"username": "filter-owner", "password": "123456"},
        )
        owner_headers = {
            "Authorization": f"Bearer {owner.json()['tokens']['access_token']}"
        }
        other = client.post(
            "/api/v1/auth/register",
            json={"username": "filter-other", "password": "123456"},
        )
        other_headers = {
            "Authorization": f"Bearer {other.json()['tokens']['access_token']}"
        }
        domain_a_resp = client.post(
            "/api/v1/domains", json={"name": "alpha.com"}, headers=owner_headers
        )
        assert domain_a_resp.status_code == 201
        domain_a = domain_a_resp.json()["domain"]
        domain_b_resp = client.post(
            "/api/v1/domains", json={"name": "beta.com"}, headers=owner_headers
        )
        assert domain_b_resp.status_code == 201
        domain_b = domain_b_resp.json()["domain"]
        other_domain_resp = client.post(
            "/api/v1/domains", json={"name": "other.com"}, headers=other_headers
        )
        assert other_domain_resp.status_code == 201
        other_domain = other_domain_resp.json()["domain"]

        rule_a = client.post(
            "/api/v1/notification-rules",
            json={
                "domain_id": domain_a["id"],
                "event_type": "domain.status_changed",
                "channel": "email",
            },
            headers=owner_headers,
        ).json()
        rule_b = client.post(
            "/api/v1/notification-rules",
            json={
                "domain_id": domain_b["id"],
                "event_type": "domain.status_changed",
                "channel": "email",
            },
            headers=owner_headers,
        ).json()
        rule_global = client.post(
            "/api/v1/notification-rules",
            json={
                "event_type": "domain.status_changed",
                "channel": "email",
            },
            headers=owner_headers,
        ).json()

        filtered = client.get(
            "/api/v1/notification-rules",
            params={"domain_id": domain_a["id"]},
            headers=owner_headers,
        )
        assert filtered.status_code == 200
        assert [item["id"] for item in filtered.json()] == [rule_a["id"]]
        assert rule_b["id"] not in [item["id"] for item in filtered.json()]
        assert rule_global["id"] not in [item["id"] for item in filtered.json()]

        missing = client.get(
            "/api/v1/notification-rules",
            params={"domain_id": str(uuid4())},
            headers=owner_headers,
        )
        assert missing.status_code == 404

        foreign = client.get(
            "/api/v1/notification-rules",
            params={"domain_id": other_domain["id"]},
            headers=owner_headers,
        )
        assert foreign.status_code == 404


@pytest.mark.asyncio
async def test_notification_rules_and_deliveries_include_domain_name(
    tmp_path: Path,
) -> None:
    from uuid import UUID, uuid4

    from domainsmanager_persistence.db import create_engine

    database = tmp_path / "domain-names.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(db_config, registration_enabled=True)
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    with TestClient(create_app(settings)) as client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": "domainname", "password": "123456"},
        )
        headers = {
            "Authorization": f"Bearer {registered.json()['tokens']['access_token']}"
        }
        domain = client.post(
            "/api/v1/domains", json={"name": "alpha.com"}, headers=headers
        ).json()["domain"]

        created = client.post(
            "/api/v1/notification-rules",
            json={
                "domain_id": domain["id"],
                "event_type": "domain.status_changed",
                "channel": "email",
            },
            headers=headers,
        )
        assert created.status_code == 201
        assert created.json()["domain_name"] == "alpha.com"
        rule_id = created.json()["id"]

        fetched = client.get(f"/api/v1/notification-rules/{rule_id}", headers=headers)
        assert fetched.status_code == 200
        assert fetched.json()["domain_name"] == "alpha.com"

        updated = client.patch(
            f"/api/v1/notification-rules/{rule_id}",
            json={"enabled": False},
            headers=headers,
        )
        assert updated.status_code == 200
        assert updated.json()["domain_name"] == "alpha.com"

        global_rule = client.post(
            "/api/v1/notification-rules",
            json={"event_type": "domain.query_failed", "channel": "email"},
            headers=headers,
        )
        assert global_rule.status_code == 201
        assert global_rule.json()["domain_name"] is None

        engine = create_engine(sqlite_database(database))
        now = datetime.now(UTC)
        try:
            async with engine.begin() as connection:
                check_id = uuid4()
                await connection.execute(
                    DomainCheck.__table__.insert().values(
                        id=check_id,
                        managed_domain_id=UUID(domain["id"]),
                        checked_at=now,
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=now,
                    )
                )
                await connection.execute(
                    NotificationOutbox.__table__.insert().values(
                        id=uuid4(),
                        notification_rule_id=UUID(rule_id),
                        managed_domain_id=UUID(domain["id"]),
                        domain_check_id=check_id,
                        event_type="domain.status_changed",
                        deduplication_key=f"{rule_id}:{domain['id']}:1",
                        payload={"domain": "alpha.com"},
                        status="sent",
                        attempt_count=1,
                        available_at=now,
                        sent_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                )
        finally:
            await engine.dispose()

        deliveries = client.get(
            "/api/v1/notification-rules/deliveries", headers=headers
        )
        assert deliveries.status_code == 200
        assert deliveries.json()[0]["domain_name"] == "alpha.com"

        deleted = client.delete(f"/api/v1/domains/{domain['id']}", headers=headers)
        assert deleted.status_code == 204

        listed_after_delete = client.get("/api/v1/notification-rules", headers=headers)
        assert listed_after_delete.status_code == 200
        by_id = {item["id"]: item for item in listed_after_delete.json()}
        assert by_id[rule_id]["domain_name"] is None

        deliveries_after_delete = client.get(
            "/api/v1/notification-rules/deliveries", headers=headers
        )
        assert deliveries_after_delete.status_code == 200
        assert deliveries_after_delete.json()[0]["domain_name"] is None
