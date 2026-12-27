from __future__ import annotations

import asyncio
import logging
import os
import socket
from asyncio import Event
from collections.abc import Awaitable, Callable

from domainsmanager_api.component_logging import (
    error_backoff_seconds,
    install_shutdown_signals,
    run_component_cycle,
    wait_or_stop,
)
from domainsmanager_api.resources import Resources, create_resources
from domainsmanager_api.runtime_policies import RuntimePolicies
from domainsmanager_api.settings import Settings, get_settings
from domainsmanager_persistence.db import run_migrations


async def create_worker_resources(settings: Settings) -> Resources:
    await run_migrations(settings.database_config())
    return create_resources(settings)


def default_worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"[:128]


async def run(
    *,
    settings: Settings | None = None,
    stop: Event | None = None,
    resource_factory: Callable[
        [Settings], Awaitable[Resources]
    ] = create_worker_resources,
    close_resources: bool = True,
) -> None:
    effective_settings = settings or get_settings()
    resources = await resource_factory(effective_settings)
    policies = RuntimePolicies()
    worker_id = os.environ.get("DOMAINSMANAGER_WORKER_ID", default_worker_id())
    effective_stop = stop or Event()
    cleanup_signals = install_shutdown_signals(effective_stop) if stop is None else None
    consecutive_errors = 0
    try:
        if isinstance(resources, Resources):
            try:
                policies = await resources.ensure_fresh_policies()
            except Exception:
                logging.getLogger(__name__).warning(
                    "Startup policy load failed for worker %s; retrying in loop",
                    worker_id,
                    exc_info=True,
                )
            try:
                await run_component_cycle(
                    "worker", worker_id, resources.scheduler.spread_overdue()
                )
            except Exception:
                logging.getLogger(__name__).warning(
                    "Startup overdue spread failed for worker %s",
                    worker_id,
                    exc_info=True,
                )
        while not effective_stop.is_set():
            try:
                if isinstance(resources, Resources):
                    policies = await resources.ensure_fresh_policies()
                ran = await run_component_cycle(
                    "worker", worker_id, resources.tasks.run_once(worker_id)
                )
                consecutive_errors = 0
            except Exception:  # noqa: BLE001 - 瞬时异常退避重试，避免后台常驻进程静默退出
                consecutive_errors += 1
                await wait_or_stop(
                    effective_stop,
                    error_backoff_seconds(
                        policies.worker_poll_interval_seconds,
                        consecutive_errors,
                    ),
                )
                continue
            if not ran:
                await wait_or_stop(
                    effective_stop,
                    policies.worker_poll_interval_seconds,
                )
    finally:
        if cleanup_signals is not None:
            cleanup_signals()
        if close_resources:
            await resources.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(run())


if __name__ == "__main__":
    main()
