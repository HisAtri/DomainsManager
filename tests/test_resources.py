import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from domainsmanager_api.resources import Resources, create_resources
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import run_migrations
from domainsmanager_persistence.models import GlobalSetting
from tests.database import sqlite_database


@pytest.mark.asyncio
async def test_database_ready_requires_current_migration(tmp_path: Path) -> None:
    database = tmp_path / "ready.db"
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    resources = create_resources(settings)
    try:
        assert not await resources.database_ready()
        await run_migrations(sqlite_database(database))
        assert await resources.database_ready()
    finally:
        await resources.close()


@pytest.mark.asyncio
async def test_ensure_fresh_policies_throttles_and_syncs_across_instances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证单进程并发节流不重复重载，且独立实例（多进程）写入策略后能按指纹感知同步。"""
    database = tmp_path / "policies.db"
    await run_migrations(sqlite_database(database))
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    worker_resources = create_resources(settings)
    api_resources = create_resources(settings)
    try:
        reload_calls = 0
        original_reload = Resources._reload_global_policies_locked

        async def tracked_reload(self):
            nonlocal reload_calls
            if self is worker_resources:
                reload_calls += 1
            return await original_reload(self)

        monkeypatch.setattr(Resources, "_reload_global_policies_locked", tracked_reload)

        # 3 个后台协程首次并发检查时，在单飞锁保护下仅执行一次全量重载。
        results = await asyncio.gather(
            worker_resources.ensure_fresh_policies(max_age_seconds=60.0),
            worker_resources.ensure_fresh_policies(max_age_seconds=60.0),
            worker_resources.ensure_fresh_policies(max_age_seconds=60.0),
        )
        assert reload_calls == 1
        assert all(item.task_max_attempts == 5 for item in results)

        # 节流窗口内再次检查，零重载。
        await worker_resources.ensure_fresh_policies(max_age_seconds=60.0)
        assert reload_calls == 1

        # 模拟另一独立进程更新 global_setting 后，窗口到期即可通过指纹变化同步最新策略。
        async with api_resources.sessions.begin() as session:
            session.add(
                GlobalSetting(
                    key="task_max_attempts",
                    value="8",
                    version=1,
                    updated_at=datetime.now(UTC),
                )
            )
        updated = await worker_resources.ensure_fresh_policies(max_age_seconds=0.0)
        assert reload_calls == 2
        assert updated.task_max_attempts == 8

        # 指纹未再变化时，即使窗口到期也仅查指纹而不触发全量重载。
        again = await worker_resources.ensure_fresh_policies(max_age_seconds=0.0)
        assert reload_calls == 2
        assert again.task_max_attempts == 8
    finally:
        await worker_resources.close()
        await api_resources.close()


@pytest.mark.asyncio
async def test_standalone_worker_resources_disable_pow_pool(tmp_path: Path) -> None:
    database = tmp_path / "no-pow-pool.db"
    await run_migrations(sqlite_database(database))
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="a" * 32,
        refresh_token_pepper="b" * 32,
    )
    resources = create_resources(settings, enable_pow_pool=False)
    try:
        async with resources.sessions.begin() as session:
            session.add_all(
                [
                    GlobalSetting(
                        key="pow_mode",
                        value="pbkdf2_sha256",
                        version=1,
                        updated_at=datetime.now(UTC),
                    ),
                    GlobalSetting(
                        key="pow_pool_size",
                        value="10",
                        version=1,
                        updated_at=datetime.now(UTC),
                    ),
                ]
            )
        await resources.reload_global_policies()
        assert resources.pow_pool.size == 0
        assert resources.pow_pool._refill_task is None
    finally:
        await resources.close()
