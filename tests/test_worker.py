from asyncio import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from domainsmanager_api.resources import Resources
from domainsmanager_api.settings import Settings
from domainsmanager_api.worker import default_worker_id, run


def test_default_worker_id_contains_a_process_suffix() -> None:
    worker_id = default_worker_id()

    assert worker_id
    assert worker_id.rsplit("-", maxsplit=1)[-1].isdigit()
    assert len(worker_id) <= 128


@pytest.mark.asyncio
async def test_worker_uses_configured_polling_and_closes_resources() -> None:
    stop = Event()
    tasks = SimpleNamespace()

    async def run_once(_: str) -> bool:
        stop.set()
        return False

    tasks.run_once = run_once
    resources = SimpleNamespace(tasks=tasks, close=AsyncMock())
    factory = AsyncMock(return_value=resources)
    settings = Settings(
        _env_file=None,
        jwt_secret_key="x",
        refresh_token_pepper="y",
        worker_poll_interval_seconds=0.1,
    )

    await run(settings=settings, stop=stop, resource_factory=factory)

    factory.assert_awaited_once_with(settings)
    resources.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_spreads_backlog_before_claiming_tasks():
    stop = Event()
    calls = []
    settings = Settings(_env_file=None, jwt_secret_key="x", refresh_token_pepper="y")
    resources = Mock(spec=Resources)
    resources.reload_global_policies = AsyncMock(return_value=settings)
    resources.close = AsyncMock()

    async def spread():
        calls.append("spread")
        return 1

    async def claim(_worker):
        calls.append("claim")
        stop.set()
        return True

    resources.scheduler = SimpleNamespace(spread_overdue=spread)
    resources.tasks = SimpleNamespace(run_once=claim)
    await run(
        settings=settings, stop=stop, resource_factory=AsyncMock(return_value=resources)
    )
    assert calls == ["spread", "claim"]
    resources.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_recovers_after_transient_cycle_error() -> None:
    stop = Event()
    attempts = 0

    async def flaky_run_once(_worker: str) -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient db lock")
        stop.set()
        return True

    resources = SimpleNamespace(
        tasks=SimpleNamespace(run_once=flaky_run_once),
        close=AsyncMock(),
    )
    settings = Settings(
        _env_file=None,
        jwt_secret_key="x",
        refresh_token_pepper="y",
        worker_poll_interval_seconds=0.05,
    )

    await run(
        settings=settings, stop=stop, resource_factory=AsyncMock(return_value=resources)
    )

    assert attempts == 2
    resources.close.assert_awaited_once()
