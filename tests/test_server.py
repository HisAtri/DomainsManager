import asyncio
from pathlib import Path

import pytest
from sqlalchemy import text

from domainsmanager_api.server import run
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import create_engine


@pytest.mark.asyncio
async def test_complete_server_starts_and_stops_all_background_components(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "server-test.db"
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database_path),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    started: list[str] = []
    stopped: list[str] = []

    async def component(*, settings: Settings, stop: asyncio.Event) -> None:
        started.append(settings.app_name)
        await stop.wait()
        stopped.append(settings.app_name)

    class Server:
        started = True

        async def serve(self) -> None:
            await asyncio.sleep(0)

    await run(
        settings=settings,
        worker_runner=component,
        scheduler_runner=component,
        notifier_runner=component,
        server_factory=lambda _: Server(),  # type: ignore[return-value]
    )

    assert started == [settings.app_name] * 3
    assert stopped == [settings.app_name] * 3
    engine = create_engine(settings.database_config())
    try:
        async with engine.connect() as connection:
            assert (
                await connection.scalar(text("SELECT COUNT(*) FROM global_setting"))
                == 0
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_server_shutdown_cancels_unresponsive_background_component(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "server-timeout.db"
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database_path),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    cancelled = False

    async def stuck_component(*, settings: Settings, stop: asyncio.Event) -> None:
        nonlocal cancelled
        del settings, stop
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled = True
            raise

    async def quick_component(*, settings: Settings, stop: asyncio.Event) -> None:
        del settings
        await stop.wait()

    class Server:
        started = True

        async def serve(self) -> None:
            await asyncio.sleep(0)

    await run(
        settings=settings,
        worker_runner=stuck_component,
        scheduler_runner=quick_component,
        notifier_runner=quick_component,
        server_factory=lambda _: Server(),  # type: ignore[return-value]
        shutdown_timeout_seconds=0.05,
    )

    assert cancelled is True


@pytest.mark.asyncio
async def test_complete_server_creates_and_closes_one_shared_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import domainsmanager_api.server as server_module
    from domainsmanager_api.resources import Resources, create_resources

    database_path = tmp_path / "server-shared.db"
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database_path),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    created: list[object] = []
    closed = 0
    original_close = Resources.close

    async def tracked_close(self: Resources) -> None:
        nonlocal closed
        closed += 1
        await original_close(self)

    def tracked_create(cfg: Settings):
        res = create_resources(cfg)
        created.append(res)
        return res

    monkeypatch.setattr(server_module, "create_resources", tracked_create)
    monkeypatch.setattr(Resources, "close", tracked_close)

    class Server:
        started = True

        async def serve(self) -> None:
            await asyncio.sleep(0.05)

    await run(
        settings=settings,
        server_factory=lambda _: Server(),  # type: ignore[return-value]
    )

    assert len(created) == 1
    assert closed == 1
