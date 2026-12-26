from datetime import UTC, datetime
from pathlib import Path

from domainsmanager_persistence.database_config import DatabaseConfig
from domainsmanager_persistence.db import create_engine, create_session_factory
from domainsmanager_persistence.models import GlobalSetting


def sqlite_database(path: str | Path = ":memory:") -> DatabaseConfig:
    return DatabaseConfig(type="sqlite", path=str(path))


async def seed_global_settings(database: DatabaseConfig, **values: object) -> None:
    """将业务策略测试覆盖值直接写入 global_setting 表，与生产配置链路保持一致。"""
    if not values:
        return
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    now = datetime.now(UTC)
    try:
        async with sessions() as session:
            for key, value in values.items():
                if isinstance(value, bool):
                    stored = str(value).lower()
                else:
                    stored = str(value)
                existing = await session.get(GlobalSetting, key)
                if existing is None:
                    session.add(
                        GlobalSetting(
                            key=key,
                            value=stored,
                            version=1,
                            updated_at=now,
                        )
                    )
                else:
                    existing.value = stored
                    existing.version += 1
                    existing.updated_at = now
            await session.commit()
    finally:
        await engine.dispose()
