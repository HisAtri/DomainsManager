from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from domainsmanager_api.main import create_app
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import (
    create_engine,
    create_session_factory,
    run_migrations,
)
from domainsmanager_persistence.models import (
    DomainCheck,
    ManagedDomain,
    SecurityAuditEvent,
)
from tests.database import seed_global_settings, sqlite_database


async def make_client(tmp_path: Path) -> TestClient:
    database = tmp_path / "admin-api.db"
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
                bootstrap_admin_username="admin",
                bootstrap_admin_password="123456",
            )
        )
    )


def login(client: TestClient, username: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/login", data={"username": username, "password": "123456"}
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['tokens']['access_token']}"}


@pytest.mark.asyncio
@pytest.mark.api
async def test_oauth_switch_preserves_credentials_and_updates_availability(
    tmp_path: Path,
) -> None:
    with await make_client(tmp_path) as client:
        headers = login(client, "admin")
        response = client.put(
            "/api/v1/admin/settings",
            headers=headers,
            json={
                "settings": [
                    {"key": "site_url", "value": "http://localhost:5173", "version": 0},
                    {"key": "github_client_id", "value": "test-client", "version": 0},
                    {
                        "key": "github_client_secret",
                        "value": "test-secret",
                        "version": 0,
                    },
                ]
            },
        )
        assert response.status_code == 200
        assert client.get("/api/v1/auth/oauth2/availability").json() == {
            "github": True,
            "linuxdo": False,
        }
        for version, enabled in enumerate([False, True]):
            saved = client.put(
                "/api/v1/admin/settings",
                headers=headers,
                json={
                    "settings": [
                        {"key": "github_enabled", "value": enabled, "version": version},
                    ]
                },
            )
            assert saved.status_code == 200
            assert (
                client.get("/api/v1/auth/oauth2/availability").json()["github"]
                is enabled
            )
            settings = {
                item["key"]: item
                for item in client.get("/api/v1/admin/settings", headers=headers).json()
            }
            assert settings["github_client_secret"]["value"] == "test-secret"
            assert settings["github_enabled"]["value"] is enabled


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_security_audit_events_are_filterable_and_sanitized(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        admin = login(client, "admin")
        member_response = client.post(
            "/api/v1/auth/register",
            json={"username": "audit-member", "password": "123456"},
        )
        member = {
            "Authorization": f"Bearer {member_response.json()['tokens']['access_token']}"
        }
        admin_id = UUID(client.get("/api/v1/auth/me", headers=admin).json()["id"])
        now = datetime(2026, 8, 28, tzinfo=UTC)
        engine = create_engine(sqlite_database(tmp_path / "admin-api.db"))
        try:
            async with create_session_factory(engine).begin() as session:
                session.add_all(
                    [
                        SecurityAuditEvent(
                            id=uuid4(),
                            actor_user_id=admin_id,
                            event_type="admin.user_banned",
                            target_type="user",
                            target_id=uuid4(),
                            request_id="request-secret",
                            ip_hash="ip-secret",
                            event_metadata={"secret": "do-not-return"},
                            occurred_at=now,
                        ),
                        SecurityAuditEvent(
                            id=uuid4(),
                            actor_user_id=admin_id,
                            event_type="admin.user_unbanned",
                            target_type="user",
                            target_id=uuid4(),
                            event_metadata={},
                            occurred_at=now.replace(day=27),
                        ),
                    ]
                )
        finally:
            await engine.dispose()

        assert (
            client.get(
                "/api/v1/admin/security-audit-events", headers=member
            ).status_code
            == 403
        )
        response = client.get(
            "/api/v1/admin/security-audit-events",
            params={"event_type": "admin.user_banned", "actor_user_id": str(admin_id)},
            headers=admin,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        assert body["items"][0]["event_type"] == "admin.user_banned"
        assert body["items"][0]["actor_username"] == "admin"
        assert body["items"][0]["actor_user_id"] == str(admin_id)
        assert body["items"][0]["request_id"] == "request-secret"
        assert body["items"][0]["event_metadata"] == {"secret": "do-not-return"}
        assert "ip_hash" not in body["items"][0]

        # 携带 X-Real-IP 登录失败与逃生登录失败应写入脱敏审计记录并填充 ip_hash。
        failed_login = client.post(
            "/api/v1/auth/login",
            data={"username": "NoSuchUser", "password": "wrong-password"},
            headers={"X-Real-IP": "198.51.100.7"},
        )
        assert failed_login.status_code == 401
        failed_escape = client.post(
            "/api/v1/auth/login",
            data={
                "username": "NoSuchUser",
                "password": "wrong-password",
                "escape_token": "invalid-escape-token",
            },
            headers={"X-Real-IP": "198.51.100.7"},
        )
        assert failed_escape.status_code == 422

        engine = create_engine(sqlite_database(tmp_path / "admin-api.db"))
        try:
            async with create_session_factory(engine)() as session:
                events = (
                    (
                        await session.execute(
                            select(SecurityAuditEvent).where(
                                SecurityAuditEvent.event_type.in_(
                                    ("auth.login_failed", "auth.escape_login_failed")
                                )
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
        finally:
            await engine.dispose()
        by_type = {event.event_type: event for event in events}
        assert "auth.login_failed" in by_type
        assert "auth.escape_login_failed" in by_type
        assert by_type["auth.login_failed"].ip_hash is not None
        assert "198.51.100.7" not in by_type["auth.login_failed"].ip_hash
        assert (
            by_type["auth.login_failed"].event_metadata["reason"]
            == "invalid_credentials"
        )


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_user_and_domain_access(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        admin = login(client, "admin")
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": "member", "password": "123456"},
        )
        assert registered.status_code == 201
        member_id = registered.json()["user"]["id"]
        member = {
            "Authorization": f"Bearer {registered.json()['tokens']['access_token']}"
        }
        domain = client.post(
            "/api/v1/domains", json={"name": "example.com"}, headers=member
        ).json()["domain"]

        assert client.get("/api/v1/admin/users", headers=member).status_code == 403
        users = client.get("/api/v1/admin/users", headers=admin)
        assert users.status_code == 200
        assert users.json()["total"] == 2
        assert users.json()["summary"] == {"total": 2, "admins": 1, "banned": 0}
        domains = client.get("/api/v1/admin/domains", headers=admin)
        assert domains.status_code == 200
        assert domains.json()["items"][0]["id"] == domain["id"]
        assert domains.json()["summary"] == {"total": 1, "monitored": 1, "deleted": 0}
        assert domains.json()["items"][0]["last_outcome"] is None
        engine = create_engine(sqlite_database(tmp_path / "admin-api.db"))
        async with engine.begin() as connection:
            await connection.execute(
                update(ManagedDomain)
                .where(ManagedDomain.id == UUID(domain["id"]))
                .values(last_outcome="not_found")
            )
        await engine.dispose()
        failed_domains = client.get("/api/v1/admin/domains", headers=admin)
        assert failed_domains.json()["items"][0]["last_outcome"] == "not_found"
        queued = client.post(
            f"/api/v1/admin/domains/{domain['id']}/refresh",
            headers={**admin, "Idempotency-Key": "admin-refresh-123"},
        )
        assert queued.status_code == 202
        assert queued.json()["domain_id"] == domain["id"]
        checks = client.get(
            f"/api/v1/admin/domain-checks?domain_id={domain['id']}", headers=admin
        )
        assert checks.status_code == 200
        assert checks.json() == {
            "items": [],
            "page": 1,
            "page_size": 20,
            "total": 0,
            "statistics": {"count_by_outcome": {}},
        }
        assert (
            client.get("/api/v1/admin/operations/metrics", headers=member).status_code
            == 403
        )
        metrics = client.get("/api/v1/admin/operations/metrics", headers=admin)
        assert metrics.status_code == 200
        assert metrics.json()["refresh_tasks"] == {
            "queued": 1,
            "running": 0,
            "expired_leases": 0,
        }
        assert metrics.json()["notification_outbox"] == {
            "pending": 0,
            "running": 0,
            "dead_letter": 0,
            "expired_leases": 0,
        }
        assert metrics.json()["overdue_monitored_domains"] == 0

        banned = client.post(
            f"/api/v1/admin/users/{member_id}/ban",
            json={"reason": "test ban"},
            headers=admin,
        )
        assert banned.status_code == 200
        assert banned.json()["status"] == "banned"
        assert (
            client.get("/api/v1/admin/users", headers=admin).json()["summary"]["banned"]
            == 1
        )
        repeated_ban = client.post(
            f"/api/v1/admin/users/{member_id}/ban",
            json={"reason": "test ban"},
            headers=admin,
        )
        assert repeated_ban.status_code == 200
        assert client.get("/api/v1/auth/me", headers=member).status_code == 403

        unbanned = client.post(f"/api/v1/admin/users/{member_id}/unban", headers=admin)
        assert unbanned.status_code == 200
        assert unbanned.json()["status"] == "active"
        repeated_unban = client.post(
            f"/api/v1/admin/users/{member_id}/unban", headers=admin
        )
        assert repeated_unban.status_code == 200
        member = login(client, "member")
        sessions = client.get(
            f"/api/v1/admin/users/{member_id}/sessions", headers=admin
        )
        assert sessions.status_code == 200
        assert sessions.json()["total"] == 2
        session_id = next(
            item["id"]
            for item in sessions.json()["items"]
            if item["revoked_at"] is None
        )
        revoked = client.post(
            f"/api/v1/admin/users/{member_id}/sessions/{session_id}/revoke",
            headers=admin,
        )
        assert revoked.status_code == 200
        assert revoked.json()["revoke_reason"] == "admin_revoked"
        repeated_revoke = client.post(
            f"/api/v1/admin/users/{member_id}/sessions/{session_id}/revoke",
            headers=admin,
        )
        assert repeated_revoke.status_code == 200
        assert client.get("/api/v1/auth/me", headers=member).status_code == 401

        engine = create_engine(sqlite_database(tmp_path / "admin-api.db"))
        async with create_session_factory(engine)() as session:
            audit_counts = dict(
                (
                    await session.execute(
                        select(SecurityAuditEvent.event_type, func.count())
                        .where(
                            SecurityAuditEvent.event_type.in_(
                                {
                                    "admin.user_banned",
                                    "admin.user_unbanned",
                                    "admin.session_revoked",
                                }
                            )
                        )
                        .group_by(SecurityAuditEvent.event_type)
                    )
                ).all()
            )
        await engine.dispose()
        assert audit_counts == {
            "admin.session_revoked": 1,
            "admin.user_banned": 1,
            "admin.user_unbanned": 1,
        }


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_list_filters_and_stable_sorting(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        admin = login(client, "admin")
        domains: dict[str, dict] = {}
        for username, name in (("zebra", "zeta.net"), ("alpha", "alpha.com")):
            registered = client.post(
                "/api/v1/auth/register",
                json={"username": username, "password": "123456"},
            )
            headers = {
                "Authorization": f"Bearer {registered.json()['tokens']['access_token']}"
            }
            domains[name] = client.post(
                "/api/v1/domains",
                json={"name": name},
                headers=headers,
            ).json()["domain"]

        checked_early = datetime(2026, 1, 1, tzinfo=UTC)
        checked_late = datetime(2026, 6, 1, tzinfo=UTC)
        engine = create_engine(sqlite_database(tmp_path / "admin-api.db"))
        async with create_session_factory(engine)() as session:
            alpha_id = UUID(domains["alpha.com"]["id"])
            zeta_id = UUID(domains["zeta.net"]["id"])
            await session.execute(
                update(ManagedDomain)
                .where(ManagedDomain.id == alpha_id)
                .values(
                    expires_at=datetime(2026, 12, 1, tzinfo=UTC),
                    registrar_expires_at=datetime(2026, 12, 1, tzinfo=UTC),
                    last_check_at=checked_late,
                    last_outcome="success",
                )
            )
            await session.execute(
                update(ManagedDomain)
                .where(ManagedDomain.id == zeta_id)
                .values(
                    monitor_enabled=False,
                    expires_at=datetime(2027, 12, 1, tzinfo=UTC),
                    registrar_expires_at=datetime(2027, 12, 1, tzinfo=UTC),
                    last_check_at=checked_early,
                    last_outcome="not_found",
                )
            )
            session.add_all(
                [
                    DomainCheck(
                        id=uuid4(),
                        managed_domain_id=zeta_id,
                        checked_at=checked_early,
                        outcome="unsupported",
                        error_code="unsupported",
                        error_message="TLD is not supported",
                        protocol="whois",
                        snapshot=None,
                        changed_fields=[],
                        is_stale=False,
                        created_at=checked_early,
                    ),
                    DomainCheck(
                        id=uuid4(),
                        managed_domain_id=alpha_id,
                        checked_at=checked_late,
                        outcome="success",
                        protocol="rdap",
                        snapshot={"domain": "alpha.com"},
                        changed_fields=[],
                        is_stale=False,
                        created_at=checked_late,
                    ),
                ]
            )
            await session.commit()
        await engine.dispose()

        users = client.get("/api/v1/admin/users?sort=username", headers=admin).json()
        assert [item["username"] for item in users["items"]] == [
            "admin",
            "alpha",
            "zebra",
        ]

        ordered = client.get("/api/v1/admin/domains?sort=name", headers=admin).json()
        assert [item["identity"]["ascii_name"] for item in ordered["items"]] == [
            "alpha.com",
            "zeta.net",
        ]
        assert ordered["summary"] == {"total": 2, "monitored": 1, "deleted": 0}
        filtered = client.get(
            "/api/v1/admin/domains"
            "?public_suffix=com&monitor_enabled=true&last_outcome=success"
            "&expires_from=2026-01-01T00:00:00Z&expires_to=2026-12-31T23:59:59Z",
            headers=admin,
        ).json()
        assert filtered["total"] == 1
        assert filtered["items"][0]["id"] == domains["alpha.com"]["id"]

        checks = client.get(
            "/api/v1/admin/domain-checks"
            "?checked_from=2026-02-01T00:00:00Z&checked_to=2026-12-31T23:59:59Z",
            headers=admin,
        ).json()
        assert checks["total"] == 1
        assert checks["items"][0]["domain_id"] == domains["alpha.com"]["id"]
        assert checks["items"][0]["domain_name"] == "alpha.com"
        assert checks["statistics"]["count_by_outcome"] == {"success": 1}

        failed = client.get(
            "/api/v1/admin/domain-checks?outcome=unsupported",
            headers=admin,
        ).json()
        assert failed["total"] == 1
        assert failed["items"][0]["domain_id"] == domains["zeta.net"]["id"]
        assert failed["items"][0]["domain_name"] == "zeta.net"
        assert failed["items"][0]["snapshot"] is None
        assert failed["items"][0]["error_code"] == "unsupported"

        by_domain_query = client.get(
            "/api/v1/admin/domain-checks?domain_query=alpha",
            headers=admin,
        ).json()
        assert by_domain_query["total"] == 1
        assert by_domain_query["items"][0]["domain_name"] == "alpha.com"

        by_username = client.get(
            "/api/v1/admin/domain-checks?username=zebra",
            headers=admin,
        ).json()
        assert by_username["total"] == 1
        assert by_username["items"][0]["domain_name"] == "zeta.net"

        audit_by_actor = client.get(
            "/api/v1/admin/security-audit-events?actor_username=alpha",
            headers=admin,
        ).json()
        assert audit_by_actor["total"] >= 1
        assert all(
            item["actor_username"] == "alpha" for item in audit_by_actor["items"]
        )


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_domain_patch_validates_if_match_empty_body_and_null_monitor(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        admin = login(client, "admin")
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": "patch-owner", "password": "123456"},
        )
        assert registered.status_code == 201
        owner = {
            "Authorization": f"Bearer {registered.json()['tokens']['access_token']}"
        }
        created = client.post(
            "/api/v1/domains",
            json={"name": "patch-test.com", "monitor_enabled": True},
            headers=owner,
        )
        assert created.status_code == 201
        domain_id = created.json()["domain"]["id"]

        assert (
            client.patch(
                f"/api/v1/admin/domains/{domain_id}",
                json={"notes": "hi"},
                headers=admin,
            ).status_code
            == 428
        )
        assert (
            client.patch(
                f"/api/v1/admin/domains/{domain_id}",
                json={"notes": "hi"},
                headers={**admin, "If-Match": "x1y"},
            ).status_code
            == 422
        )
        assert (
            client.patch(
                f"/api/v1/admin/domains/{domain_id}",
                json={},
                headers={**admin, "If-Match": '"1"'},
            ).status_code
            == 422
        )
        assert (
            client.patch(
                f"/api/v1/admin/domains/{domain_id}",
                json={"monitor_enabled": None},
                headers={**admin, "If-Match": '"1"'},
            ).status_code
            == 422
        )
        ok = client.patch(
            f"/api/v1/admin/domains/{domain_id}",
            json={"notes": "updated"},
            headers={**admin, "If-Match": '"1"'},
        )
        assert ok.status_code == 200
        assert ok.headers["ETag"] == '"2"'

        refreshed = client.post(
            f"/api/v1/admin/domains/{domain_id}/refresh",
            headers={**admin, "Idempotency-Key": "admin-refresh-001"},
        )
        assert refreshed.status_code == 202
        location = refreshed.headers["Location"]
        assert "/api/v1/admin/tasks/" in location
        task_id = refreshed.json()["id"]
        assert (
            client.get(f"/api/v1/admin/tasks/{task_id}", headers=admin).status_code
            == 200
        )
        assert (
            client.get(f"/api/v1/admin/tasks/{task_id}", headers=owner).status_code
            == 403
        )


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_list_users_matches_email_query(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        admin = login(client, "admin")
        registered = client.post(
            "/api/v1/auth/register",
            json={
                "username": "mail-owner",
                "password": "123456",
                "email": "needle@example.com",
            },
        )
        assert registered.status_code == 201
        response = client.get(
            "/api/v1/admin/users",
            params={"query": "needle@example"},
            headers=admin,
        )
        assert response.status_code == 200
        assert [item["username"] for item in response.json()["items"]] == ["mail-owner"]


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_settings_endpoints_set_no_store_header(tmp_path: Path) -> None:
    with await make_client(tmp_path) as client:
        admin = login(client, "admin")
        listed = client.get("/api/v1/admin/settings", headers=admin)
        assert listed.status_code == 200
        assert listed.headers["Cache-Control"] == "no-store"

        batch = client.put(
            "/api/v1/admin/settings",
            headers=admin,
            json={
                "settings": [
                    {
                        "key": "smtp_password",
                        "value": "secret-pass",
                        "version": 0,
                    }
                ]
            },
        )
        assert batch.status_code == 200
        assert batch.headers["Cache-Control"] == "no-store"

        single = client.put(
            "/api/v1/admin/settings/smtp_password",
            headers={**admin, "If-Match": "1"},
            json={"value": "secret-pass-2"},
        )
        assert single.status_code == 200
        assert single.headers["Cache-Control"] == "no-store"


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_create_user_ignores_registration_enabled_and_manages_role_and_password(
    tmp_path: Path,
) -> None:
    database = tmp_path / "admin-user-ops.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(db_config, registration_enabled=False)
    client = TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(database),
                jwt_secret_key="a" * 32,
                refresh_token_pepper="b" * 32,
                bootstrap_admin_username="admin",
                bootstrap_admin_password="password123",
            )
        )
    )
    with client:
        # 匿名注册关闭时拒绝普通游客注册。
        assert (
            client.post(
                "/api/v1/auth/register",
                json={"username": "anon-user", "password": "password123"},
            ).status_code
            == 403
        )
        admin_login = client.post(
            "/api/v1/auth/login",
            data={"username": "admin", "password": "password123"},
        )
        assert admin_login.status_code == 200
        admin_id = admin_login.json()["user"]["id"]
        admin = {
            "Authorization": f"Bearer {admin_login.json()['tokens']['access_token']}"
        }

        # 管理员手动创建用户不受 registration_enabled=False 影响。
        created = client.post(
            "/api/v1/admin/users",
            headers=admin,
            json={
                "username": "manual-user",
                "password": "password123",
                "email": "manual@example.com",
                "role": "user",
            },
        )
        assert created.status_code == 201
        member_id = created.json()["id"]
        assert created.json()["role"] == "user"
        assert created.json()["email"] == "manual@example.com"

        duplicate = client.post(
            "/api/v1/admin/users",
            headers=admin,
            json={"username": "MANUAL-USER", "password": "password123"},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "username_taken"

        # 管理员不能降级自己。
        self_demote = client.patch(
            f"/api/v1/admin/users/{admin_id}",
            headers=admin,
            json={"role": "user"},
        )
        assert self_demote.status_code == 409
        assert self_demote.json()["code"] == "cannot_demote_self"

        # 提权新用户为管理员，然后由新管理员降级原管理员应成功；此时再降级自己仍受保护。
        promoted = client.patch(
            f"/api/v1/admin/users/{member_id}",
            headers=admin,
            json={"role": "admin"},
        )
        assert promoted.status_code == 200
        assert promoted.json()["role"] == "admin"

        member_login = client.post(
            "/api/v1/auth/login",
            data={"username": "manual-user", "password": "password123"},
        )
        assert member_login.status_code == 200
        member_token = member_login.json()["tokens"]["access_token"]
        member_headers = {"Authorization": f"Bearer {member_token}"}

        # 重置密码必须传入 new_password。
        missing_pw = client.post(
            f"/api/v1/admin/users/{member_id}/reset-password",
            headers=admin,
            json={},
        )
        assert missing_pw.status_code == 422

        reset = client.post(
            f"/api/v1/admin/users/{member_id}/reset-password",
            headers=admin,
            json={"new_password": "new-password-456"},
        )
        assert reset.status_code == 200
        assert reset.headers["Cache-Control"] == "no-store"

        # 原会话应立即失效，旧密码不能登录，新密码可以登录。
        assert client.get("/api/v1/auth/me", headers=member_headers).status_code == 401
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "manual-user", "password": "password123"},
            ).status_code
            == 401
        )
        relogin = client.post(
            "/api/v1/auth/login",
            data={"username": "manual-user", "password": "new-password-456"},
        )
        assert relogin.status_code == 200


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_domain_search_supports_idn_and_escapes_like_wildcards(
    tmp_path: Path,
) -> None:
    with await make_client(tmp_path) as client:
        admin = login(client, "admin")
        created = client.post(
            "/api/v1/domains",
            headers=admin,
            json={"name": "例え.jp", "monitor_enabled": False},
        )
        assert created.status_code == 201
        created_plain = client.post(
            "/api/v1/domains",
            headers=admin,
            json={"name": "plain-example.com", "monitor_enabled": False},
        )
        assert created_plain.status_code == 201

        idn_hits = client.get(
            "/api/v1/admin/domains", params={"query": "例え"}, headers=admin
        )
        assert idn_hits.status_code == 200
        assert [
            item["identity"]["unicode_name"] for item in idn_hits.json()["items"]
        ] == ["例え.jp"]

        # `%` 与 `_` 必须作为字面量转义，不能退化为匹配全表的通配符。
        wildcard_domains = client.get(
            "/api/v1/admin/domains", params={"query": "%"}, headers=admin
        )
        assert wildcard_domains.status_code == 200
        assert wildcard_domains.json()["total"] == 0

        wildcard_users = client.get(
            "/api/v1/admin/users", params={"query": "%"}, headers=admin
        )
        assert wildcard_users.status_code == 200
        assert wildcard_users.json()["total"] == 0


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_refresh_policy_rejects_overflow_and_time_filters_normalize_utc(
    tmp_path: Path,
) -> None:
    with await make_client(tmp_path) as client:
        admin = login(client, "admin")

        # 刷新策略上限必须与全局配置注册表一致，防止超大整数落库后破坏策略重载。
        overflow = client.patch(
            "/api/v1/admin/settings/refresh-policy",
            headers=admin,
            json={"successful_refresh_ttl_seconds": 10**15},
        )
        assert overflow.status_code == 422

        valid = client.patch(
            "/api/v1/admin/settings/refresh-policy",
            headers=admin,
            json={"successful_refresh_ttl_seconds": 2_592_000},
        )
        assert valid.status_code == 200
        assert valid.json()["successful_refresh_ttl_seconds"] == 2_592_000

        # 管理端三个时间范围列表接口均应兼容无时区 ISO 时间，并拒绝起止倒序。
        for path, start_key, end_key in (
            ("/api/v1/admin/security-audit-events", "occurred_from", "occurred_to"),
            ("/api/v1/admin/domain-checks", "checked_from", "checked_to"),
            ("/api/v1/admin/domains", "expires_from", "expires_to"),
        ):
            ok = client.get(
                path,
                params={
                    start_key: "2026-01-01T00:00:00",
                    end_key: "2026-12-31T23:59:59",
                },
                headers=admin,
            )
            assert ok.status_code == 200
            inverted = client.get(
                path,
                params={
                    start_key: "2026-12-31T23:59:59Z",
                    end_key: "2026-01-01T00:00:00Z",
                },
                headers=admin,
            )
            assert inverted.status_code == 422
            assert inverted.json()["code"] == "validation_error"
