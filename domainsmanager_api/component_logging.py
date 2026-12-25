"""Structured, low-noise events for background component work cycles."""

from __future__ import annotations

import asyncio
import json
import logging
import signal
from asyncio import Event
from collections.abc import Awaitable, Callable
from time import perf_counter

logger = logging.getLogger("domainsmanager.components")


def install_shutdown_signals(stop: Event) -> Callable[[], None]:
    """为独立后台进程注册 SIGTERM/SIGINT 优雅退出处理器，避免强杀导致租约滞留。"""
    loop = asyncio.get_running_loop()
    installed: list[int] = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            continue
        installed.append(sig)

    def cleanup() -> None:
        for sig in installed:
            loop.remove_signal_handler(sig)

    return cleanup


async def wait_or_stop(stop: Event, timeout: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=max(0.0, timeout))
    except TimeoutError:
        pass


def error_backoff_seconds(base_interval: float, consecutive_errors: int) -> float:
    """瞬时异常时按指数退避休眠（上限 30 秒），避免热循环打爆数据库。"""
    base = max(0.05, min(base_interval, 5.0))
    return min(30.0, base * (2 ** max(0, min(consecutive_errors - 1, 5))))


async def run_component_cycle[T](
    component: str,
    instance_id: str,
    operation: Awaitable[T],
) -> T:
    started_at = perf_counter()
    try:
        result = await operation
    except Exception as error:
        logger.error(
            json.dumps(
                {
                    "event": "component_cycle_failed",
                    "component": component,
                    "instance_id": instance_id,
                    "error_type": type(error).__name__,
                    "duration_ms": round((perf_counter() - started_at) * 1000, 3),
                },
                separators=(",", ":"),
            )
        )
        raise
    if result:
        logger.info(
            json.dumps(
                {
                    "event": "component_cycle_completed",
                    "component": component,
                    "instance_id": instance_id,
                    "processed": int(result),
                    "duration_ms": round((perf_counter() - started_at) * 1000, 3),
                },
                separators=(",", ":"),
            )
        )
    return result
