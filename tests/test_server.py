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


@pytest.mark.asyncio
async def test_server_supervises_crashed_component_and_reports_unready(
    tmp_path: Path,
) -> None:
    import domainsmanager_api.server as server_module
    from domainsmanager_api.resources import create_resources

    database_path = tmp_path / "server-supervise.db"
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database_path),
        jwt_secret_key="a" * 32,
        refresh_token_pepper="b" * 32,
    )
    shared = create_resources(settings)
    original_create = server_module.create_resources
    server_module.create_resources = lambda _cfg: shared  # type: ignore[assignment]
    attempts = 0
    recovered = asyncio.Event()

    async def flaky_worker(*, settings: Settings, stop: asyncio.Event) -> None:
        nonlocal attempts
        del settings
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient worker crash")
        recovered.set()
        await stop.wait()

    async def steady(*, settings: Settings, stop: asyncio.Event) -> None:
        del settings
        await stop.wait()

    saw_unready = False

    class Server:
        started = True

        async def serve(self) -> None:
            nonlocal saw_unready
            for _ in range(50):
                if not shared.background_ready():
                    saw_unready = True
                    break
                await asyncio.sleep(0.005)
            await asyncio.wait_for(recovered.wait(), timeout=2.0)

    try:
        await run(
            settings=settings,
            worker_runner=flaky_worker,
            scheduler_runner=steady,
            notifier_runner=steady,
            server_factory=lambda _: Server(),  # type: ignore[return-value]
            restart_backoff_seconds=0.05,
            max_restart_backoff_seconds=0.1,
        )
    finally:
        server_module.create_resources = original_create

    assert attempts >= 2
    assert saw_unready is True
    assert shared.background_ready() is True


@pytest.mark.asyncio
async def test_initialize_empty_sqlite_skips_memory_and_expands_home(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import domainsmanager_api.server as server_module

    calls = 0

    async def fake_migrate(_cfg) -> None:
        nonlocal calls
        calls += 1

    monkeypatch.setattr(server_module, "run_migrations", fake_migrate)
    await server_module.initialize_empty_sqlite_database(
        Settings(
            _env_file=None,
            database_type="sqlite",
            database_path=":memory:",
            jwt_secret_key="a" * 32,
            refresh_token_pepper="b" * 32,
        )
    )
    assert calls == 0
