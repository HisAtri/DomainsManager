"""Run the complete DomainsManager backend in one process."""

from __future__ import annotations

import asyncio
import logging
from asyncio import Event
from collections.abc import Awaitable, Callable
from pathlib import Path

import uvicorn

from domainsmanager_api.main import create_app
from domainsmanager_api.notifier_worker import run as run_notifier
from domainsmanager_api.resources import Resources, create_resources
from domainsmanager_api.scheduler import run as run_scheduler
from domainsmanager_api.settings import Settings, get_settings
from domainsmanager_api.worker import run as run_worker
from domainsmanager_persistence.database_config import DatabaseType
from domainsmanager_persistence.db import run_migrations

logger = logging.getLogger("domainsmanager.server")
BackgroundRunner = Callable[..., Awaitable[None]]


async def create_background_resources(settings: Settings) -> Resources:
    """Create isolated component resources after the API has migrated the DB."""
    return create_resources(settings)


async def run_worker_after_startup(
    *,
    settings: Settings,
    stop: Event,
    shared_resources: Resources | None = None,
) -> None:
    if shared_resources is not None:

        async def reuse(_: Settings) -> Resources:
            return shared_resources

        await run_worker(
            settings=settings,
            stop=stop,
            resource_factory=reuse,
            close_resources=False,
        )
        return
    await run_worker(
        settings=settings,
        stop=stop,
        resource_factory=create_background_resources,
    )


async def run_scheduler_after_startup(
    *,
    settings: Settings,
    stop: Event,
    shared_resources: Resources | None = None,
) -> None:
    if shared_resources is not None:

        async def reuse(_: Settings) -> Resources:
            return shared_resources

        await run_scheduler(
            settings=settings,
            stop=stop,
            resource_factory=reuse,
            close_resources=False,
        )
        return
    await run_scheduler(
        settings=settings,
        stop=stop,
        resource_factory=create_background_resources,
    )


async def run_notifier_after_startup(
    *,
    settings: Settings,
    stop: Event,
    shared_resources: Resources | None = None,
) -> None:
    if shared_resources is not None:

        async def reuse(_: Settings) -> Resources:
            return shared_resources

        await run_notifier(
            settings=settings,
            stop=stop,
            resource_factory=reuse,
            close_resources=False,
        )
        return
    await run_notifier(
        settings=settings,
        stop=stop,
        resource_factory=create_background_resources,
    )


async def run(
    *,
    settings: Settings | None = None,
    worker_runner: BackgroundRunner = run_worker_after_startup,
    scheduler_runner: BackgroundRunner = run_scheduler_after_startup,
    notifier_runner: BackgroundRunner = run_notifier_after_startup,
    server_factory: Callable[[uvicorn.Config], uvicorn.Server] = uvicorn.Server,
    shutdown_timeout_seconds: float = 10.0,
    restart_backoff_seconds: float = 1.0,
    max_restart_backoff_seconds: float = 30.0,
) -> None:
    """Serve HTTP and process refresh, scheduling, and notification work."""
    effective_settings = settings or get_settings()
    await initialize_empty_sqlite_database(effective_settings)
    # 一体化进程内共享单一 Resources / 数据库连接池，避免创建 4 倍连接池及加重 SQLite 写锁竞争。
    shared_resources = create_resources(effective_settings)
    stop = Event()
    config = uvicorn.Config(
        create_app(
            effective_settings,
            resource_factory=lambda _: shared_resources,
            manage_resources=False,
        ),
        host=effective_settings.server_host,
        port=effective_settings.server_port,
    )
    server = server_factory(config)
    background: list[asyncio.Task[None]] = []
    server_task = asyncio.create_task(server.serve())

    def _invoke(
        runner: BackgroundRunner, default_runner: BackgroundRunner
    ) -> Awaitable[None]:
        if runner is default_runner:
            return runner(
                settings=effective_settings,
                stop=stop,
                shared_resources=shared_resources,
            )
        return runner(settings=effective_settings, stop=stop)

    async def _supervise(
        name: str, runner: BackgroundRunner, default_runner: BackgroundRunner
    ) -> None:
        # 监督后台组件：异常退出时记录错误、标记不健康（/health/ready 返回 503）并带退避自动重拉。
        delay = max(0.01, restart_backoff_seconds)
        cap = max(delay, max_restart_backoff_seconds)
        attempt = 0
        shared_resources.background_health[name] = True
        while not stop.is_set():
            attempt += 1
            if attempt > 1:
                logger.info(
                    "Restarting background component %s (attempt %d)",
                    name,
                    attempt,
                )
                shared_resources.background_health[name] = True
            try:
                await _invoke(runner, default_runner)
                if not stop.is_set():
                    shared_resources.background_health[name] = False
                    logger.error(
                        "Background component %s exited unexpectedly before shutdown; retrying in %.2fs",
                        name,
                        delay,
                    )
                else:
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                shared_resources.background_health[name] = False
                logger.exception(
                    "Background component %s crashed; retrying in %.2fs",
                    name,
                    delay,
                )
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
                return
            except TimeoutError:
                delay = min(cap, delay * 2)

    try:
        while not server.started:
            if server_task.done():
                await server_task
            await asyncio.sleep(0.01)
        background = [
            asyncio.create_task(
                _supervise("worker", worker_runner, run_worker_after_startup),
                name="worker",
            ),
            asyncio.create_task(
                _supervise("scheduler", scheduler_runner, run_scheduler_after_startup),
                name="scheduler",
            ),
            asyncio.create_task(
                _supervise("notifier", notifier_runner, run_notifier_after_startup),
                name="notifier",
            ),
        ]
        await server_task
    finally:
        stop.set()
        if not server_task.done():
            server_task.cancel()
        await asyncio.gather(server_task, return_exceptions=True)
        if background:
            _, pending = await asyncio.wait(
                background, timeout=max(0.0, shutdown_timeout_seconds)
            )
            # 超过优雅退出宽限期后主动取消卡住的后台任务，避免进程停机挂死。
            for task in pending:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
        # 在所有后台组件完全停止后统一释放共享连接池与限流资源。
        await shared_resources.close()


async def initialize_empty_sqlite_database(settings: Settings) -> None:
    """Create the schema for a new local SQLite database before app startup.

    Dedicated production deployments still run migrations explicitly. This only
    covers the all-in-one command's first launch when its configured SQLite
    database file does not exist yet.
    """
    if settings.database_type is not DatabaseType.SQLITE:
        return
    path = settings.database_path
    if path is None or path == ":memory:" or Path(path).expanduser().exists():
        return
    await run_migrations(settings.database_config())


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
