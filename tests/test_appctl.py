import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from domainsmanager_api.appctl import run as appctl_run
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import (
    create_engine,
    create_session_factory,
    run_migrations,
)
from domainsmanager_persistence.models import (
    AppUser,
    AuthSession,
    GlobalSetting,
    ManagedDomain,
    SecurityAuditEvent,
)
from tests.database import sqlite_database


@pytest.mark.asyncio
async def test_appctl_user_command_tree_full_lifecycle(tmp_path: Path) -> None:
    database = tmp_path / "appctl.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="a" * 32,
        refresh_token_pepper="b" * 32,
    )

    def capture():
        out: list[str] = []
        err: list[str] = []
        return out, err

    # 创建第一个管理员并验证逃生链接兼容顶层命令。
    out, err = capture()
    code = await appctl_run(
        [
            "user",
            "create",
            "rootadmin",
            "--password",
            "password123",
            "--email",
            "root@example.com",
            "--role",
            "admin",
            "--json",
        ],
        settings=settings,
        output=out.append,
        error_output=err.append,
    )
    assert code == 0, err
    admin_data = json.loads(out[0])
    assert admin_data["role"] == "admin"
    assert admin_data["email"] == "root@example.com"

    # 最后一个活跃管理员不允许降级或删除。
    out, err = capture()
    assert (
        await appctl_run(
            ["user", "set-role", "rootadmin", "user"],
            settings=settings,
            output=out.append,
            error_output=err.append,
        )
        == 1
    )
    assert "last active administrator" in err[0]

    out, err = capture()
    assert (
        await appctl_run(
            ["user", "delete", "rootadmin", "--yes"],
            settings=settings,
            output=out.append,
            error_output=err.append,
        )
        == 1
    )
    assert "last active administrator" in err[0]

    # 创建普通用户、查询、列表、提权、重置密码并删除（含关联域名/设置/审计引用）。
    out, err = capture()
    assert (
        await appctl_run(
            ["user", "create", "alice", "--password", "password123", "--json"],
            settings=settings,
            output=out.append,
            error_output=err.append,
        )
        == 0
    )
    alice_id = json.loads(out[0])["id"]

    out, err = capture()
    assert (
        await appctl_run(
            ["user", "list", "--query", "ali", "--json"],
            settings=settings,
            output=out.append,
            error_output=err.append,
        )
        == 0
    )
    assert [item["username"] for item in json.loads(out[0])["items"]] == ["alice"]

    out, err = capture()
    assert (
        await appctl_run(
            ["user", "get", alice_id, "--json"],
            settings=settings,
            output=out.append,
            error_output=err.append,
        )
        == 0
    )
    assert json.loads(out[0])["username"] == "alice"

    out, err = capture()
    assert (
        await appctl_run(
            ["user", "set-role", "alice", "admin", "--json"],
            settings=settings,
            output=out.append,
            error_output=err.append,
        )
        == 0
    )
    assert json.loads(out[0])["role"] == "admin"

    # 插入关联的会话、域名、全局设置更新者与审计记录，验证 reset-password 吊销会话且 delete 安全级联/置空。
    now = datetime.now(UTC)
    engine = create_engine(db_config)
    try:
        from uuid import UUID

        alice_uuid = UUID(alice_id)
        async with create_session_factory(engine).begin() as session:
            session.add(
                AuthSession(
                    id=uuid4(),
                    user_id=alice_uuid,
                    created_at=now,
                    last_seen_at=now,
                    absolute_expires_at=now,
                )
            )
            session.add(
                ManagedDomain(
                    id=uuid4(),
                    user_id=alice_uuid,
                    name_ascii="alice.example.com",
                    name_unicode="alice.example.com",
                    registrable_domain="example.com",
                    public_suffix="com",
                    tld="com",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                GlobalSetting(
                    key="site_name",
                    value="DomainsManager",
                    version=1,
                    updated_by_user_id=alice_uuid,
                    updated_at=now,
                )
            )
            session.add(
                SecurityAuditEvent(
                    id=uuid4(),
                    actor_user_id=alice_uuid,
                    event_type="admin.global_setting_updated",
                    target_type="global_setting",
                    event_metadata={"key": "site_name"},
                    occurred_at=now,
                )
            )

        out, err = capture()
        assert (
            await appctl_run(
                [
                    "user",
                    "reset-password",
                    "alice",
                    "--password",
                    "new-password-456",
                    "--json",
                ],
                settings=settings,
                output=out.append,
                error_output=err.append,
            )
            == 0
        )
        async with create_session_factory(engine)() as session:
            revoked = (
                await session.execute(
                    select(AuthSession.revoke_reason).where(
                        AuthSession.user_id == alice_uuid
                    )
                )
            ).scalar_one()
            assert revoked == "cli_password_reset"

        out, err = capture()
        assert (
            await appctl_run(
                ["user", "delete", "alice", "--yes", "--json"],
                settings=settings,
                output=out.append,
                error_output=err.append,
            )
            == 0
        )
        assert json.loads(out[0])["event"] == "user_deleted"

        async with create_session_factory(engine)() as session:
            assert await session.get(AppUser, alice_uuid) is None
            assert (
                await session.execute(
                    select(ManagedDomain).where(ManagedDomain.user_id == alice_uuid)
                )
            ).all() == []
            setting = await session.get(GlobalSetting, "site_name")
            assert setting is not None and setting.updated_by_user_id is None
            audit_rows = (
                (
                    await session.execute(
                        select(SecurityAuditEvent).where(
                            SecurityAuditEvent.event_type == "cli.user_deleted"
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(audit_rows) == 1
            assert audit_rows[0].actor_user_id is None
    finally:
        await engine.dispose()

    # 非法邮箱格式应在落库前被拒绝，避免后续 API 响应序列化触发 HTTP 500。
    out, err = capture()
    assert (
        await appctl_run(
            [
                "user",
                "create",
                "bad-email-user",
                "--password",
                "password123",
                "--email",
                "not-an-email",
            ],
            settings=settings,
            output=out.append,
            error_output=err.append,
        )
        == 2
    )
    assert any("Invalid email" in line for line in err)

    # 顶层 escape-login 保持向后兼容。
    out, err = capture()
    assert (
        await appctl_run(
            ["escape-login", "--json"],
            settings=settings,
            output=out.append,
            error_output=err.append,
        )
        == 0
    )
    assert json.loads(out[0])["event"] == "anti_bot_escape_created"
