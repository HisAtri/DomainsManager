from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from domainsmanager_api.email_verification import (
    begin,
    confirm,
    resend_available,
    validate_allowlist,
    validate_site_url,
)
from domainsmanager_persistence.db import (
    create_engine,
    create_session_factory,
    run_migrations,
)
from domainsmanager_persistence.models import AppUser, EmailVerificationChallenge
from tests.database import sqlite_database


@pytest.mark.asyncio
async def test_verification_promotes_pending_email_once(tmp_path: Path) -> None:
    database = sqlite_database(tmp_path / "verification.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    user_id = uuid4()
    now = datetime(2026, 8, 30, tzinfo=UTC)
    try:
        async with sessions() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="verify",
                    username_normalized="verify",
                    password_hash="hash",
                    email="old@example.test",
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        async with sessions() as session:
            link = await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
            token = link.split("#token=", 1)[1]
        async with sessions() as session:
            assert not await resend_available(session, user_id)
        async with sessions() as session:
            user = await confirm(session, token)
            assert user.email == "new@example.test"
            assert user.pending_email is None
            assert user.email_verified_at is not None
        async with sessions() as session:
            assert (
                await session.execute(
                    select(AppUser.email).where(AppUser.id == user_id)
                )
            ).scalar_one() == "new@example.test"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_resending_keeps_previous_verification_links_valid(
    tmp_path: Path,
) -> None:
    database = sqlite_database(tmp_path / "verification-resend.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    user_id = uuid4()
    now = datetime(2026, 8, 30, tzinfo=UTC)
    try:
        async with sessions() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="resend",
                    username_normalized="resend",
                    password_hash="hash",
                    email=None,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        async with sessions() as session:
            first = await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
        async with sessions() as session:
            second = await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
        assert first != second
        async with sessions() as session:
            user = await confirm(session, first.split("#token=", 1)[1])
            assert user.email == "new@example.test"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_legacy_resend_invalidated_link_is_recovered_while_email_is_pending(
    tmp_path: Path,
) -> None:
    database = sqlite_database(tmp_path / "verification-legacy-resend.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    user_id = uuid4()
    now = datetime.now(UTC)
    try:
        async with sessions() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="legacy-resend",
                    username_normalized="legacy-resend",
                    password_hash="hash",
                    email=None,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        async with sessions() as session:
            first_link = await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
            await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
            challenges = (
                (
                    await session.execute(
                        select(EmailVerificationChallenge).order_by(
                            EmailVerificationChallenge.created_at
                        )
                    )
                )
                .scalars()
                .all()
            )
            challenges[0].consumed_at = challenges[1].created_at
            await session.commit()
        async with sessions() as session:
            user = await confirm(session, first_link.split("#token=", 1)[1])
            assert user.email == "new@example.test"
            assert user.pending_email is None
        async with sessions() as session:
            with pytest.raises(HTTPException):
                await confirm(session, first_link.split("#token=", 1)[1])
    finally:
        await engine.dispose()


def test_allowlist_and_site_url_validation() -> None:
    validate_allowlist("person@gmail.com", "@gmail.com\n@example.org")
    with pytest.raises(HTTPException):
        validate_allowlist("person@invalid.test", "@gmail.com")
    assert (
        validate_site_url("https://console.example.test/")
        == "https://console.example.test"
    )
    with pytest.raises(ValueError):
        validate_site_url("https://user:pass@example.test")


@pytest.mark.asyncio
async def test_setting_values_parses_false_boolean_string(tmp_path: Path) -> None:
    from domainsmanager_api.email_verification import setting_values
    from domainsmanager_api.settings import Settings
    from domainsmanager_persistence.models import GlobalSetting

    database = sqlite_database(tmp_path / "verification-bool.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    now = datetime.now(UTC)
    try:
        async with sessions() as session:
            session.add(
                GlobalSetting(
                    key="email_verification_enabled",
                    value="false",
                    version=1,
                    updated_at=now,
                )
            )
            await session.commit()
        async with sessions() as session:
            values = await setting_values(
                session,
                Settings(_env_file=None),
            )
            assert values["email_verification_enabled"] is False
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.api
async def test_register_validates_email_before_creating_account_and_defers_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    import domainsmanager_api.api.auth as auth_api
    from domainsmanager_api.main import create_app
    from domainsmanager_api.settings import Settings

    sent: list[tuple[str, str]] = []

    async def fake_send(recipient: str, link: str, _sessions) -> None:
        sent.append((recipient, link))

    monkeypatch.setattr(auth_api, "send_verification_email", fake_send)

    from tests.database import seed_global_settings

    database = tmp_path / "register-verify.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(
        db_config,
        site_url="https://console.example.test",
        registration_enabled=True,
        email_verification_enabled=True,
        email_domain_allowlist="@gmail.com",
    )
    client = TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(database),
                jwt_secret_key="x",
                refresh_token_pepper="y",
            )
        )
    )
    with client:
        missing = client.post(
            "/api/v1/auth/register",
            json={"username": "noemail", "password": "Password123!"},
        )
        assert missing.status_code == 422
        assert missing.json()["code"] == "email_verification_required"
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "noemail", "password": "Password123!"},
            ).status_code
            == 401
        )

        disallowed = client.post(
            "/api/v1/auth/register",
            json={
                "username": "badmail",
                "password": "Password123!",
                "email": "bad@blocked.org",
            },
        )
        assert disallowed.status_code == 422
        assert disallowed.json()["code"] == "email_domain_not_allowed"
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "badmail", "password": "Password123!"},
            ).status_code
            == 401
        )

        allowed = client.post(
            "/api/v1/auth/register",
            json={
                "username": "goodmail",
                "password": "Password123!",
                "email": "alice@gmail.com",
            },
        )
        assert allowed.status_code == 201
        user = allowed.json()["user"]
        assert user["email"] is None
        assert user["email_verified_at"] is None
        assert user["pending_email"] == "alice@gmail.com"
        assert len(sent) == 1
        assert sent[0][0] == "alice@gmail.com"


@pytest.mark.asyncio
@pytest.mark.api
async def test_email_change_preserves_verified_state_clears_pending_and_enforces_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    import domainsmanager_api.api.auth as auth_api
    from domainsmanager_api.main import create_app
    from domainsmanager_api.settings import Settings
    from tests.database import seed_global_settings

    sent: list[tuple[str, str]] = []

    async def fake_send(recipient: str, link: str, _sessions) -> None:
        sent.append((recipient, link))

    monkeypatch.setattr(auth_api, "send_verification_email", fake_send)

    database = tmp_path / "email-state.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(
        db_config,
        site_url="https://console.example.test",
        registration_enabled=True,
        email_verification_enabled=False,
        email_domain_allowlist="@gmail.com",
    )
    client = TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(database),
                jwt_secret_key="x",
                refresh_token_pepper="y",
                bootstrap_admin_username="email-admin",
                bootstrap_admin_password="Password123!",
            )
        )
    )
    with client:
        # 关闭邮箱验证时，白名单依然应对注册邮箱生效。
        blocked_reg = client.post(
            "/api/v1/auth/register",
            json={
                "username": "blocked-user",
                "password": "Password123!",
                "email": "u@blocked.org",
            },
        )
        assert blocked_reg.status_code == 422
        assert blocked_reg.json()["code"] == "email_domain_not_allowed"

        ok_reg = client.post(
            "/api/v1/auth/register",
            json={
                "username": "valid-user",
                "password": "Password123!",
                "email": "first@gmail.com",
            },
        )
        assert ok_reg.status_code == 201
        user_headers = {
            "Authorization": f"Bearer {ok_reg.json()['tokens']['access_token']}"
        }
        admin_login = client.post(
            "/api/v1/auth/login",
            data={"username": "email-admin", "password": "Password123!"},
        )
        admin_headers = {
            "Authorization": f"Bearer {admin_login.json()['tokens']['access_token']}"
        }

        # 开启邮箱验证并先确认初始邮箱
        toggle = client.put(
            "/api/v1/admin/settings/email_verification_enabled",
            json={"value": True},
            headers={**admin_headers, "If-Match": "1"},
        )
        assert toggle.status_code == 200
        req1 = client.patch(
            "/api/v1/auth/me",
            json={"email": "verified@gmail.com"},
            headers=user_headers,
        )
        assert req1.status_code == 200
        token1 = sent[-1][1].split("#token=", 1)[1]
        confirmed = client.post(
            "/api/v1/auth/email-verifications/confirm", json={"token": token1}
        )
        assert confirmed.status_code == 200
        me = client.get("/api/v1/auth/me", headers=user_headers)
        assert me.status_code == 200
        verified_at = me.json()["email_verified_at"]
        assert verified_at is not None

        # 申请更换新邮箱时，原已验证邮箱的 email_verified_at 不应被提前清空。
        req2 = client.patch(
            "/api/v1/auth/me",
            json={"email": "next@gmail.com"},
            headers=user_headers,
        )
        assert req2.status_code == 200
        assert req2.json()["email"] == "verified@gmail.com"
        assert req2.json()["email_verified_at"] == verified_at
        assert req2.json()["pending_email"] == "next@gmail.com"

        # 清空邮箱后应同步清除 pending_email。
        cleared = client.patch(
            "/api/v1/auth/me",
            json={"email": None},
            headers=user_headers,
        )
        assert cleared.status_code == 200
        assert cleared.json()["email"] is None
        assert cleared.json()["pending_email"] is None


@pytest.mark.asyncio
@pytest.mark.api
async def test_email_confirmation_rejects_banned_user_and_disallowed_domain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from domainsmanager_api.main import create_app
    from domainsmanager_api.settings import Settings
    from tests.database import seed_global_settings

    sent: list[tuple[str, str]] = []

    async def fake_send(email: str, link: str, _sessions) -> None:
        sent.append((email, link))

    monkeypatch.setattr(
        "domainsmanager_api.api.auth.send_verification_email", fake_send
    )
    database = tmp_path / "ev-ban-allow.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(
        db_config,
        registration_enabled=True,
        email_verification_enabled=True,
        site_url="https://domains.example.com",
        email_domain_allowlist="@allowed.com",
    )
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
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "username": "ban-ev-user",
                "password": "password123",
                "email": "user@allowed.com",
            },
        )
        assert reg.status_code == 201
        user_id = reg.json()["user"]["id"]
        token = sent[-1][1].split("#token=", 1)[1]

        admin = client.post(
            "/api/v1/auth/login",
            data={"username": "admin", "password": "password123"},
        )
        admin_headers = {
            "Authorization": f"Bearer {admin.json()['tokens']['access_token']}"
        }
        assert (
            client.post(
                f"/api/v1/admin/users/{user_id}/ban",
                headers=admin_headers,
                json={"reason": "test ban"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/auth/email-verifications/confirm", json={"token": token}
            ).status_code
            == 422
        )

        # 解封后收紧白名单，旧链接也应被拦截。
        assert (
            client.post(
                f"/api/v1/admin/users/{user_id}/unban", headers=admin_headers
            ).status_code
            == 200
        )
        settings_rows = client.get(
            "/api/v1/admin/settings", headers=admin_headers
        ).json()
        allow_ver = next(
            row["version"]
            for row in settings_rows
            if row["key"] == "email_domain_allowlist"
        )
        assert (
            client.put(
                "/api/v1/admin/settings/email_domain_allowlist",
                headers={**admin_headers, "If-Match": str(allow_ver)},
                json={"value": "@corp.com"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/auth/email-verifications/confirm", json={"token": token}
            ).status_code
            == 422
        )


@pytest.mark.asyncio
async def test_email_verification_reserve_blocks_concurrent_and_releases_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from domainsmanager_api.email_verification import (
        release_challenge,
        reserve_challenge,
    )
    from domainsmanager_api.main import create_app
    from domainsmanager_api.settings import Settings
    from tests.database import seed_global_settings

    database = tmp_path / "ev-concurrency.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(
        db_config,
        registration_enabled=True,
        email_verification_enabled=True,
        site_url="https://domains.example.com",
        email_domain_allowlist="@allowed.com",
    )
    engine = create_engine(db_config)
    sessions = create_session_factory(engine)
    now = datetime(2026, 12, 30, tzinfo=UTC)
    user_id = uuid4()
    try:
        async with sessions.begin() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="reserve-user",
                    username_normalized="reserve-user",
                    password_hash="hash",
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
        async with sessions() as s1:
            first_id = await reserve_challenge(
                s1, user_id=user_id, email="u@allowed.com", token="tok-1"
            )
            assert first_id is not None
        # 冷却期内第二次预占必须被拦截，阻断并发发信竞态。
        async with sessions() as s2:
            second_id = await reserve_challenge(
                s2, user_id=user_id, email="u@allowed.com", token="tok-2"
            )
            assert second_id is None
        # 模拟发信失败回滚预占后，允许立即重新预占。
        async with sessions() as s3:
            await release_challenge(s3, challenge_id=first_id)
        async with sessions() as s4:
            retried_id = await reserve_challenge(
                s4, user_id=user_id, email="u@allowed.com", token="tok-3"
            )
            assert retried_id is not None
    finally:
        await engine.dispose()

    # 验证 resend 接口复核邮箱验证开关与域名白名单（使用独立空库以触发默认管理员引导）。
    api_db = tmp_path / "ev-resend-policy.db"
    api_db_config = sqlite_database(api_db)
    await run_migrations(api_db_config)
    await seed_global_settings(
        api_db_config,
        registration_enabled=True,
        email_verification_enabled=True,
        site_url="https://domains.example.com",
        email_domain_allowlist="@allowed.com",
    )
    sent: list[tuple[str, str]] = []

    async def fake_send(recipient: str, link: str, _sessions) -> None:
        sent.append((recipient, link))

    monkeypatch.setattr(
        "domainsmanager_api.api.auth.send_verification_email", fake_send
    )
    client = TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(api_db),
                jwt_secret_key="a" * 32,
                refresh_token_pepper="b" * 32,
                bootstrap_admin_username="admin",
                bootstrap_admin_password="password123",
            )
        )
    )
    with client:
        reg = client.post(
            "/api/v1/auth/register",
            json={
                "username": "resend-policy-user",
                "password": "password123",
                "email": "user@allowed.com",
            },
        )
        assert reg.status_code == 201
        user_headers = {
            "Authorization": f"Bearer {reg.json()['tokens']['access_token']}"
        }
        admin = client.post(
            "/api/v1/auth/login",
            data={"username": "admin", "password": "password123"},
        )
        admin_headers = {
            "Authorization": f"Bearer {admin.json()['tokens']['access_token']}"
        }
        settings_rows = client.get(
            "/api/v1/admin/settings", headers=admin_headers
        ).json()
        allow_ver = next(
            row["version"]
            for row in settings_rows
            if row["key"] == "email_domain_allowlist"
        )
        assert (
            client.put(
                "/api/v1/admin/settings/email_domain_allowlist",
                headers={**admin_headers, "If-Match": str(allow_ver)},
                json={"value": "@corp.com"},
            ).status_code
            == 200
        )
        # 域名不再在白名单中时，resend 应返回 422 email_domain_not_allowed。
        denied = client.post(
            "/api/v1/auth/me/email-verifications/resend", headers=user_headers
        )
        assert denied.status_code == 422
        assert denied.json()["code"] == "email_domain_not_allowed"

        ev_ver = next(
            row["version"]
            for row in settings_rows
            if row["key"] == "email_verification_enabled"
        )
        assert (
            client.put(
                "/api/v1/admin/settings/email_verification_enabled",
                headers={**admin_headers, "If-Match": str(ev_ver)},
                json={"value": False},
            ).status_code
            == 200
        )
        disabled = client.post(
            "/api/v1/auth/me/email-verifications/resend", headers=user_headers
        )
        assert disabled.status_code == 409
        assert disabled.json()["code"] == "email_verification_not_pending"

        # 验证重发邮件过程中若用户并发完成邮箱确认，重发接口收尾不会将 pending_email 反向写回。
        assert (
            client.put(
                "/api/v1/admin/settings/email_domain_allowlist",
                headers={**admin_headers, "If-Match": str(allow_ver + 1)},
                json={"value": "@allowed.com"},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/v1/admin/settings/email_verification_enabled",
                headers={**admin_headers, "If-Match": str(ev_ver + 1)},
                json={"value": True},
            ).status_code
            == 200
        )
        original_token = sent[0][1].split("#token=")[1]

        # 跳过冷却期：直接将已有挑战创建时间回拨，以便立即触发重发。
        async def backdate_challenges() -> None:
            e = create_engine(api_db_config)
            sf = create_session_factory(e)
            try:
                async with sf.begin() as s:
                    rows = (
                        (await s.execute(select(EmailVerificationChallenge)))
                        .scalars()
                        .all()
                    )
                    for row in rows:
                        row.created_at = row.created_at - timedelta(minutes=5)
            finally:
                await e.dispose()

        await backdate_challenges()

        async def confirm_during_send(recipient: str, link: str, sessions) -> None:
            sent.append((recipient, link))
            async with sessions() as confirm_session:
                await confirm(confirm_session, original_token)

        monkeypatch.setattr(
            "domainsmanager_api.api.auth.send_verification_email", confirm_during_send
        )
        resent = client.post(
            "/api/v1/auth/me/email-verifications/resend", headers=user_headers
        )
        assert resent.status_code == 200
        me = client.get("/api/v1/auth/me", headers=user_headers)
        assert me.status_code == 200
        assert me.json()["email"] == "user@allowed.com"
        assert me.json()["pending_email"] is None
