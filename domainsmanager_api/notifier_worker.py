from __future__ import annotations

import asyncio
import logging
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
from domainsmanager_api.worker import default_worker_id
from domainsmanager_persistence.db import run_migrations


async def create_notifier_resources(settings: Settings) -> Resources:
    await run_migrations(settings.database_config())
    # 独立 Notifier 不对外提供 HTTP 接口，禁用 PoW 预生成池以节省 CPU 与内存。
    return create_resources(settings, enable_pow_pool=False)


async def run(
    *,
    settings: Settings | None = None,
    stop: Event | None = None,
    resource_factory: Callable[
        [Settings], Awaitable[Resources]
    ] = create_notifier_resources,
    close_resources: bool = True,
) -> None:
    effective = settings or get_settings()
    resources = await resource_factory(effective)
    policies = RuntimePolicies()
    stopped = stop or Event()
    cleanup_signals = install_shutdown_signals(stopped) if stop is None else None
    worker_id = default_worker_id()
    consecutive_errors = 0
    try:
        if isinstance(resources, Resources):
            try:
                policies = await resources.ensure_fresh_policies()
            except Exception:
                logging.getLogger(__name__).warning(
                    "Startup policy load failed for notifier %s; retrying in loop",
                    worker_id,
                    exc_info=True,
                )
        while not stopped.is_set():
            try:
                if isinstance(resources, Resources):
                    policies = await resources.ensure_fresh_policies()
                delivered = await run_component_cycle(
                    "notifier", worker_id, resources.notifier.run_once(worker_id)
                )
                consecutive_errors = 0
            except Exception:  # noqa: BLE001 - 瞬时异常退避重试，避免后台常驻进程静默退出
                consecutive_errors += 1
                await wait_or_stop(
                    stopped,
                    error_backoff_seconds(
                        policies.notification_worker_poll_interval_seconds,
                        consecutive_errors,
                    ),
                )
                continue
            if not delivered:
                await wait_or_stop(
                    stopped,
                    policies.notification_worker_poll_interval_seconds,
                )
    finally:
        if cleanup_signals is not None:
            cleanup_signals()
        if close_resources:
            await resources.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(run())
