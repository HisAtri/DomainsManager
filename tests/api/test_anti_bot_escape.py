"""反机器人双模式逃生登录（管理端长期管理员绑定链接 + appctl 15 分钟一次性链接）回归测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from domainsmanager_api import appctl
from domainsmanager_api.main import create_app
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import (
    create_engine,
    create_session_factory,
    run_migrations,
)
from domainsmanager_persistence.models import AntiBotEscapeToken
from tests.database import seed_global_settings, sqlite_database


@pytest.mark.asyncio
@pytest.mark.api
async def test_persistent_admin_escape_login_and_regeneration(tmp_path: Path) -> None:
    database = tmp_path / "escape-admin.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(
        db_config,
        registration_enabled=True,
        site_url="https://console.example.com",
    )
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
        bootstrap_admin_username="escape-admin",
        bootstrap_admin_password="Password123!",
    )
    client = TestClient(create_app(settings))
    with client:
        # 先注册一个普通用户，再通过管理员开启 Turnstile（填入无效密钥模拟配置错误）。
        user_reg = client.post(
            "/api/v1/auth/register",
            json={"username": "normal-user", "password": "Password123!"},
        )
        assert user_reg.status_code == 201
        user_id = user_reg.json()["user"]["id"]
        user_headers = {
            "Authorization": f"Bearer {user_reg.json()['tokens']['access_token']}"
        }

        admin_login = client.post(
            "/api/v1/auth/login",
            data={"username": "escape-admin", "password": "Password123!"},
        )
        assert admin_login.status_code == 200
        admin_id = admin_login.json()["user"]["id"]
        admin_headers = {
            "Authorization": f"Bearer {admin_login.json()['tokens']['access_token']}"
        }

        # 非管理员不可访问逃生入口配置接口。
        assert (
            client.get(
                "/api/v1/admin/settings/anti-bot-escape", headers=user_headers
            ).status_code
            == 403
        )

        # 不允许绑定非管理员账号。
        invalid_target = client.put(
            "/api/v1/admin/settings/anti-bot-escape",
            json={"target_user_id": user_id, "regenerate": True},
            headers=admin_headers,
        )
        assert invalid_target.status_code == 422

        # 为管理员生成长期逃生入口。
        created = client.put(
            "/api/v1/admin/settings/anti-bot-escape",
            json={"target_user_id": admin_id, "regenerate": True},
            headers=admin_headers,
        )
        assert created.status_code == 200
        assert created.headers.get("cache-control") == "no-store"
        payload = created.json()
        assert payload["enabled"] is True
        assert payload["target_user_id"] == admin_id
        assert payload["path"].startswith("/escape/")
        assert payload["url"] == f"https://console.example.com{payload['path']}"
        first_token = payload["path"].removeprefix("/escape/")

        # 开启 Turnstile（使用无效密钥），常规登录应因反机器人校验失败而受阻。
        turnstile_on = client.put(
            "/api/v1/admin/settings",
            json={
                "settings": [
                    {"key": "anti_bot_mode", "version": 0, "value": "turnstile"},
                    {
                        "key": "turnstile_site_key",
                        "version": 0,
                        "value": "invalid-site-key",
                    },
                    {
                        "key": "turnstile_secret_key",
                        "version": 0,
                        "value": "invalid-secret-key",
                    },
                ]
            },
            headers=admin_headers,
        )
        assert turnstile_on.status_code == 200

        blocked = client.post(
            "/api/v1/auth/login",
            data={"username": "escape-admin", "password": "Password123!"},
        )
        assert blocked.status_code == 422
        assert blocked.json()["code"] == "anti_bot_verification_failed"

        # 绑定管理员使用长期逃生入口可反复免反机器人验证登录。
        for _ in range(2):
            escaped = client.post(
                "/api/v1/auth/login",
                data={
                    "username": "escape-admin",
                    "password": "Password123!",
                    "escape_token": first_token,
                },
            )
            assert escaped.status_code == 200
            assert escaped.json()["user"]["username"] == "escape-admin"

        # 非绑定用户使用该长期逃生入口必须被拒绝。
        wrong_user = client.post(
            "/api/v1/auth/login",
            data={
                "username": "normal-user",
                "password": "Password123!",
                "escape_token": first_token,
            },
        )
        assert wrong_user.status_code == 422
        assert wrong_user.json()["code"] == "anti_bot_verification_failed"

        # 重新生成后旧链接立即失效，新链接生效。
        rotated = client.put(
            "/api/v1/admin/settings/anti-bot-escape",
            json={"target_user_id": admin_id, "regenerate": True},
            headers=admin_headers,
        )
        assert rotated.status_code == 200
        second_token = rotated.json()["path"].removeprefix("/escape/")
        assert second_token != first_token

        assert (
            client.post(
                "/api/v1/auth/login",
                data={
                    "username": "escape-admin",
                    "password": "Password123!",
                    "escape_token": first_token,
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/auth/login",
                data={
                    "username": "escape-admin",
                    "password": "Password123!",
                    "escape_token": second_token,
                },
            ).status_code
            == 200
        )

        # 停用后新链接也失效。
        revoked = client.delete(
            "/api/v1/admin/settings/anti-bot-escape", headers=admin_headers
        )
        assert revoked.status_code == 204
        assert (
            client.post(
                "/api/v1/auth/login",
                data={
                    "username": "escape-admin",
                    "password": "Password123!",
                    "escape_token": second_token,
                },
            ).status_code
            == 422
        )


@pytest.mark.asyncio
@pytest.mark.api
async def test_appctl_one_time_escape_login_works_for_any_user_and_consumes_once(
    tmp_path: Path,
) -> None:
    database = tmp_path / "escape-cli.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(
        db_config,
        registration_enabled=True,
        site_url="https://console.example.com",
    )
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
        bootstrap_admin_username="cli-admin",
        bootstrap_admin_password="Password123!",
    )
    client = TestClient(create_app(settings))
    with client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"username": "any-user", "password": "Password123!"},
        )
        assert reg.status_code == 201
        admin_login = client.post(
            "/api/v1/auth/login",
            data={"username": "cli-admin", "password": "Password123!"},
        )
        admin_headers = {
            "Authorization": f"Bearer {admin_login.json()['tokens']['access_token']}"
        }
        # 开启图形验证码拦截常规登录。
        assert (
            client.put(
                "/api/v1/admin/settings/anti_bot_mode",
                json={"value": "image_captcha"},
                headers={**admin_headers, "If-Match": "0"},
            ).status_code
            == 200
        )

        lines: list[str] = []
        exit_code = await appctl.run(
            ["escape-login", "--json"], settings=settings, output=lines.append
        )
        assert exit_code == 0
        payload = json.loads(lines[0])
        assert payload["kind"] == "one_time_emergency"
        assert payload["path"].startswith("/escape/")
        assert payload["url"] == f"https://console.example.com{payload['path']}"
        token = payload["path"].removeprefix("/escape/")

        # 输错密码不会提前消耗一次性令牌。
        bad_pwd = client.post(
            "/api/v1/auth/login",
            data={
                "username": "any-user",
                "password": "WrongPassword!",
                "escape_token": token,
            },
        )
        assert bad_pwd.status_code == 401

        # 任意用户凭正确密码可通过该一次性令牌登录。
        ok = client.post(
            "/api/v1/auth/login",
            data={
                "username": "any-user",
                "password": "Password123!",
                "escape_token": token,
            },
        )
        assert ok.status_code == 200
        assert ok.json()["user"]["username"] == "any-user"

        # 单次消费后再次使用必须失败。
        replayed = client.post(
            "/api/v1/auth/login",
            data={
                "username": "any-user",
                "password": "Password123!",
                "escape_token": token,
            },
        )
        assert replayed.status_code == 422

        # 生成另一条令牌并模拟过期，验证过期后不可登录。
        lines2: list[str] = []
        assert (
            await appctl.run(
                ["escape-login", "--json"], settings=settings, output=lines2.append
            )
            == 0
        )
        expired_token = json.loads(lines2[0])["path"].removeprefix("/escape/")
        engine = create_engine(db_config)
        sessions = create_session_factory(engine)
        try:
            async with sessions() as session, session.begin():
                await session.execute(
                    update(AntiBotEscapeToken)
                    .where(AntiBotEscapeToken.kind == "one_time_emergency")
                    .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
                )
        finally:
            await engine.dispose()

        assert (
            client.post(
                "/api/v1/auth/login",
                data={
                    "username": "cli-admin",
                    "password": "Password123!",
                    "escape_token": expired_token,
                },
            ).status_code
            == 422
        )


@pytest.mark.asyncio
@pytest.mark.api
async def test_finalize_escape_login_rejects_revoked_persistent_token(
    tmp_path: Path,
) -> None:
    from uuid import uuid4

    from domainsmanager_api.anti_bot_escape import (
        PERSISTENT_ADMIN_KIND,
        finalize_escape_login,
    )
    from domainsmanager_persistence.models import AppUser

    database = tmp_path / "escape-revoke-race.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    engine = create_engine(db_config)
    sessions = create_session_factory(engine)
    now = datetime.now(UTC)
    admin_id, token_id = uuid4(), uuid4()
    try:
        async with sessions.begin() as session:
            session.add(
                AppUser(
                    id=admin_id,
                    username="race-admin",
                    username_normalized="race-admin",
                    password_hash="hash",
                    role="admin",
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            session.add(
                AntiBotEscapeToken(
                    id=token_id,
                    kind=PERSISTENT_ADMIN_KIND,
                    token_hash="f" * 64,
                    token_value="secret-val",
                    target_user_id=admin_id,
                    revoked_at=now,
                    created_at=now,
                )
            )
        async with sessions() as session:
            ok = await finalize_escape_login(
                session,
                token_id=token_id,
                token_kind=PERSISTENT_ADMIN_KIND,
                user_id=admin_id,
                request_id="req-race",
            )
            assert ok is False
    finally:
        await engine.dispose()
