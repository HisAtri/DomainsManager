"""Release 前 P0/P1 稳定性与安全加固回归测试。"""

from __future__ import annotations

import smtplib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from domainsmanager_api import cli, expiration_backfill
from domainsmanager_api.main import create_app
from domainsmanager_api.notifier import deliver
from domainsmanager_api.rate_limit import MemoryRateLimitStore
from domainsmanager_api.resources import create_resources
from domainsmanager_api.settings import Settings, get_settings
from domainsmanager_application.notifications import (
    NotificationDeliveryFailure,
    OutboxMessage,
)
from domainsmanager_application.tasks import RefreshTaskService
from domainsmanager_lookup import DomainLookup, LookupErrorCode
from domainsmanager_lookup._internal.errors import LookupFailedError
from domainsmanager_lookup._internal.services.domain_lookup import DomainLookupService
from domainsmanager_persistence.auth import SqlAlchemyUnitOfWorkFactory
from domainsmanager_persistence.db import (
    create_engine,
    create_session_factory,
    run_migrations,
)
from domainsmanager_persistence.models import (
    AppUser,
    DomainCheck,
    DomainRefreshTask,
    ManagedDomain,
    NotificationOutbox,
    NotificationRule,
)
from tests.database import sqlite_database


def _create_admin_client(tmp_path) -> TestClient:
    app = create_app(
        Settings(
            database_type="sqlite",
            database_path=str(tmp_path / "hardening.db"),
            jwt_secret_key="test-jwt-secret",
            refresh_token_pepper="test-pepper",
            bootstrap_admin_username="admin",
            bootstrap_admin_password="AdminPassword123!",
            migrate_on_startup=True,
        )
    )
    return TestClient(app)


def _admin_headers(client: TestClient) -> dict[str, str]:
    login = client.post(
        "/api/v1/auth/login",
        data={"username": "admin", "password": "AdminPassword123!"},
    )
    assert login.status_code == 200
    payload = login.json()
    token = payload.get("access_token") or payload["tokens"]["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_empty_non_nullable_string_settings_do_not_brick_api(tmp_path) -> None:
    """P0-1: 保存空字符串 turnstile_site_key 等不可空策略字段不得导致服务崩溃。"""
    with _create_admin_client(tmp_path) as client:
        headers = _admin_headers(client)
        listing = client.get("/api/v1/admin/settings", headers=headers)
        assert listing.status_code == 200
        versions = {item["key"]: item["version"] for item in listing.json()}

        response = client.put(
            "/api/v1/admin/settings",
            headers=headers,
            json={
                "settings": [
                    {
                        "key": "turnstile_site_key",
                        "value": "",
                        "version": versions["turnstile_site_key"],
                    },
                    {
                        "key": "turnstile_secret_key",
                        "value": "",
                        "version": versions["turnstile_secret_key"],
                    },
                    {
                        "key": "email_domain_allowlist",
                        "value": "",
                        "version": versions["email_domain_allowlist"],
                    },
                ]
            },
        )
        assert response.status_code == 200
        # 确认后续请求与策略刷新均正常
        assert client.get("/api/v1/admin/settings", headers=headers).status_code == 200


def test_batch_settings_enforces_runtime_policy_cross_field_validation(
    tmp_path,
) -> None:
    """P0-2: PUT /admin/settings 批量保存必须校验 RuntimePolicies 跨字段约束。"""
    with _create_admin_client(tmp_path) as client:
        headers = _admin_headers(client)
        listing = client.get("/api/v1/admin/settings", headers=headers)
        versions = {item["key"]: item["version"] for item in listing.json()}

        response = client.put(
            "/api/v1/admin/settings",
            headers=headers,
            json={
                "settings": [
                    {
                        "key": "task_retry_base_seconds",
                        "value": 300,
                        "version": versions["task_retry_base_seconds"],
                    },
                    {
                        "key": "task_retry_max_seconds",
                        "value": 60,
                        "version": versions["task_retry_max_seconds"],
                    },
                ]
            },
        )
        assert response.status_code == 422
        assert response.json()["code"] == "validation_error"
        # 确认未写入脏数据且服务仍然可用
        assert client.get("/api/v1/admin/settings", headers=headers).status_code == 200


@pytest.mark.asyncio
async def test_database_ready_uses_packaged_alembic_config(tmp_path) -> None:
    """P0-3: Resources.database_ready 复用 create_alembic_config 正确检查迁移状态。"""
    db_path = tmp_path / "ready.db"
    settings = Settings(
        database_type="sqlite",
        database_path=str(db_path),
        jwt_secret_key="test-jwt-secret",
        refresh_token_pepper="test-pepper",
    )
    await run_migrations(settings.database_config())
    resources = create_resources(settings)
    try:
        assert await resources.database_ready() is True
    finally:
        await resources.close()


def test_multi_worker_rejects_memory_rate_limit_backend(monkeypatch) -> None:
    """多 Worker 启动必须拒绝 memory 限流后端，防止跨进程防重放与限流失效。"""
    monkeypatch.setenv("DOMAINSMANAGER_WORKERS", "2")
    monkeypatch.setenv("DOMAINSMANAGER_JWT_SECRET_KEY", "test-secret")
    monkeypatch.setenv("DOMAINSMANAGER_REFRESH_TOKEN_PEPPER", "test-pepper")
    monkeypatch.setenv("DOMAINSMANAGER_RATE_LIMIT_BACKEND", "memory")
    monkeypatch.setenv("DOMAINSMANAGER_DATABASE_TYPE", "sqlite")
    monkeypatch.setenv("DOMAINSMANAGER_DATABASE_PATH", ":memory:")
    get_settings.cache_clear()

    try:
        with pytest.raises(SystemExit, match="DOMAINSMANAGER_RATE_LIMIT_BACKEND=redis"):
            cli.main()
    finally:
        get_settings.cache_clear()

    app = create_app(
        Settings(
            database_type="sqlite",
            database_path=":memory:",
            jwt_secret_key="test-secret",
            refresh_token_pepper="test-pepper",
            rate_limit_backend="memory",
            migrate_on_startup=False,
        )
    )
    with (
        pytest.raises(RuntimeError, match="DOMAINSMANAGER_RATE_LIMIT_BACKEND=redis"),
        TestClient(app),
    ):
        pass


@pytest.mark.asyncio
async def test_expiration_backfill_script_runs_without_attribute_error(
    tmp_path, monkeypatch
) -> None:
    """P1-6: expiration_backfill.run 正确访问 resources.tasks。"""
    db_path = tmp_path / "backfill.db"
    monkeypatch.setenv("DOMAINSMANAGER_DATABASE_TYPE", "sqlite")
    monkeypatch.setenv("DOMAINSMANAGER_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("DOMAINSMANAGER_JWT_SECRET_KEY", "test-secret")
    monkeypatch.setenv("DOMAINSMANAGER_REFRESH_TOKEN_PEPPER", "test-pepper")
    queued = await expiration_backfill.run(limit=10)
    assert queued == 0


@pytest.mark.asyncio
async def test_memory_rate_limit_store_enforces_max_entries() -> None:
    """P1-7: MemoryRateLimitStore 超限时主动淘汰旧条目保证内存有界。"""
    store = MemoryRateLimitStore(max_entries=2)
    for idx in range(5):
        allowed, _ = await store.consume(f"subject-{idx}", "normal", "rev", 5, 60)
        assert allowed is True
    assert len(store._windows) <= 2


@pytest.mark.asyncio
async def test_transient_5xx_and_transport_errors_are_retryable() -> None:
    """P1-10: 上游 HTTP 503 与网络连接错误应归类为 TEMPORARY_FAILURE 以支持重试。"""
    request = httpx.Request("GET", "https://rdap.example/domain/example.com")
    response_503 = httpx.Response(503, request=request)

    class _FailingClient:
        def __init__(self, exc: Exception) -> None:
            self._exc = exc

        async def query(self, domain, endpoint):
            raise self._exc

    class _StaticEndpointProvider:
        async def discover(self, domain):
            from domainsmanager_lookup._internal.models.registry import (
                RegistryEndpoint,
            )

            now = datetime.now(UTC)
            return RegistryEndpoint(
                key=domain.public_suffix,
                tld=domain.tld,
                rdap_urls=["https://rdap.example/"],
                whois_server=None,
                fetched_at=now,
                expires_at=now + timedelta(days=1),
            )

    for exc in (
        httpx.HTTPStatusError("503", request=request, response=response_503),
        httpx.ConnectError("connection reset", request=request),
    ):
        service = DomainLookupService(
            endpoint_provider=_StaticEndpointProvider(),
            clients={"rdap": _FailingClient(exc)},
            protocol_order=("rdap",),
        )
        with pytest.raises(LookupFailedError) as captured:
            await service.lookup("example.com")
        assert (
            DomainLookup._classify_error(captured.value)
            == LookupErrorCode.TEMPORARY_FAILURE
        )
        await service.close()


@pytest.mark.asyncio
async def test_expired_lease_poison_pill_and_initial_failure_next_check(
    tmp_path,
) -> None:
    """P1-9 & P1-12 & P1-13: 过期耗尽任务收口、首次失败补齐 next_check_at、过期幂等键可复用。"""
    database = sqlite_database(tmp_path / "tasks.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    uow_factory = SqlAlchemyUnitOfWorkFactory(sessions)
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    user_id = uuid4()
    domain_id = uuid4()
    try:
        async with sessions.begin() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="task-user",
                    username_normalized="task-user",
                    password_hash="hash",
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            session.add(
                ManagedDomain(
                    id=domain_id,
                    user_id=user_id,
                    name_ascii="example.com",
                    name_unicode="example.com",
                    registrable_domain="example.com",
                    public_suffix="com",
                    tld="com",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    next_check_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            poison_task_id = uuid4()
            session.add(
                DomainRefreshTask(
                    id=poison_task_id,
                    user_id=user_id,
                    managed_domain_id=domain_id,
                    status="running",
                    origin="monitor_enabled",
                    force_refresh=False,
                    attempt_count=5,
                    max_attempts=5,
                    available_at=now - timedelta(minutes=10),
                    lease_token=uuid4(),
                    lease_owner="crashed-worker",
                    lease_until=now - timedelta(minutes=1),
                    created_at=now - timedelta(minutes=10),
                    updated_at=now - timedelta(minutes=5),
                )
            )

        # P1-12: claim 必须把已耗尽 max_attempts 的过期租约任务收口为 failed，
        # 同时为首次刷新崩溃且 next_check_at 为空的监控域名补齐下次检查时间，避免被永久遗忘。
        expected_next = now + timedelta(days=7)
        async with uow_factory() as uow:
            claimed = await uow.tasks.claim(
                "worker-2",
                now,
                now + timedelta(minutes=2),
                next_check_at=expected_next,
            )
            await uow.commit()
        assert claimed is None
        async with sessions() as session:
            poison = await session.get(DomainRefreshTask, poison_task_id)
            assert poison is not None
            assert poison.status == "failed"
            assert poison.error_code == "lease_expired_exhausted"
            poison_domain = await session.get(ManagedDomain, domain_id)
            assert poison_domain is not None
            assert poison_domain.next_check_at is not None
            assert poison_domain.last_outcome == "lease_expired_exhausted"
            # 重置 next_check_at 为空以独立验证 complete_failure 路径同样会补齐调度时间
            poison_domain.next_check_at = None
            await session.commit()

        # P1-9: 首次刷新终态失败时必须补齐 next_check_at 防止域名脱离调度
        lookup = AsyncMock()
        lookup.lookup = AsyncMock(
            return_value=[
                AsyncMock(
                    succeeded=False,
                    snapshot=None,
                    error_code=LookupErrorCode.UNEXPECTED_RESPONSE,
                    error_message="boom",
                    retry_after=None,
                )
            ]
        )
        task_service = RefreshTaskService(
            unit_of_work=uow_factory, lookup=lookup, clock=lambda: now
        )
        enqueued = await task_service.enqueue(
            user_id, domain_id, force_refresh=True, idempotency_key="first-key"
        )
        assert await task_service.run_once("worker-2") is True
        async with sessions() as session:
            domain = await session.get(ManagedDomain, domain_id)
            assert domain is not None
            assert domain.next_check_at is not None

        # P1-13: 超过 24 小时后同名幂等键不再命中旧任务，而是新建任务
        later = now + timedelta(days=2)
        later_service = RefreshTaskService(
            unit_of_work=uow_factory, lookup=lookup, clock=lambda: later
        )
        enqueued_later = await later_service.enqueue(
            user_id, domain_id, force_refresh=True, idempotency_key="first-key"
        )
        assert enqueued_later.id != enqueued.id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_outbox_fencing_and_smtp_error_classification(
    tmp_path, monkeypatch
) -> None:
    """P1-14, P1-15, P1-21: Outbox SQLite 租约围栏、规则禁用跳过待发、SMTP 认证错误不可重试。"""
    database = sqlite_database(tmp_path / "outbox.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    uow_factory = SqlAlchemyUnitOfWorkFactory(sessions)
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    user_id = uuid4()
    domain_id = uuid4()
    rule_id = uuid4()
    outbox_id = uuid4()
    try:
        async with sessions.begin() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="notify-user",
                    username_normalized="notify-user",
                    password_hash="hash",
                    email="notify@example.com",
                    email_verified_at=now,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            session.add(
                ManagedDomain(
                    id=domain_id,
                    user_id=user_id,
                    name_ascii="notify.example",
                    name_unicode="notify.example",
                    registrable_domain="notify.example",
                    public_suffix="example",
                    tld="example",
                    statuses=[],
                    nameservers=[],
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            check_id = uuid4()
            session.add(
                DomainCheck(
                    id=check_id,
                    managed_domain_id=domain_id,
                    checked_at=now,
                    duration_ms=10,
                    outcome="unexpected_response",
                    changed_fields=[],
                    is_stale=False,
                    created_at=now,
                )
            )
            session.add(
                NotificationRule(
                    id=rule_id,
                    user_id=user_id,
                    managed_domain_id=domain_id,
                    event_type="domain.query_failed",
                    channel="email",
                    channel_config={},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            session.add(
                NotificationOutbox(
                    id=outbox_id,
                    notification_rule_id=rule_id,
                    managed_domain_id=domain_id,
                    domain_check_id=check_id,
                    event_type="domain.query_failed",
                    deduplication_key="dedup-1",
                    payload={"domain": "notify.example"},
                    status="pending",
                    available_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )

        # P1-21: 错误 lease_token 无法更新已认领的 outbox
        async with uow_factory() as uow:
            msg = await uow.notifications.claim_outbox(
                "w1", now, now + timedelta(minutes=2), max_attempts=5
            )
            await uow.commit()
        assert msg is not None
        async with uow_factory() as uow:
            ok = await uow.notifications.complete_outbox(
                msg.id, uuid4(), now, outcome="success", response_status_code=200
            )
            await uow.commit()
        assert ok is False

        # P1-14: 禁用规则时同步将 pending outbox 置为 skipped
        pending_id = uuid4()
        async with sessions.begin() as session:
            session.add(
                NotificationOutbox(
                    id=pending_id,
                    notification_rule_id=rule_id,
                    managed_domain_id=domain_id,
                    domain_check_id=check_id,
                    event_type="domain.query_failed",
                    deduplication_key="dedup-2",
                    payload={"domain": "notify.example"},
                    status="pending",
                    available_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
        async with uow_factory() as uow:
            rule = await uow.notifications.get(user_id, rule_id)
            assert rule is not None
            await uow.notifications.update(
                replace(rule, is_enabled=False, updated_at=now)
            )
            await uow.commit()
        async with sessions() as session:
            skipped = (
                await session.execute(
                    select(NotificationOutbox.status).where(
                        NotificationOutbox.id == pending_id
                    )
                )
            ).scalar_one()
        assert skipped == "skipped"

        # P1-15: SMTPAuthenticationError 归类为不可重试的 auth_error
        def _fail_auth(*_args, **_kwargs):
            raise smtplib.SMTPAuthenticationError(535, b"Invalid credentials")

        monkeypatch.setattr("domainsmanager_api.notifier._send_email", _fail_auth)
        with pytest.raises(NotificationDeliveryFailure) as err:
            await deliver(
                OutboxMessage(
                    id=outbox_id,
                    lease_token=uuid4(),
                    channel="email",
                    channel_config={},
                    payload={"domain": "notify.example"},
                    attempt_count=1,
                    recipient_email="notify@example.com",
                ),
                sessions,
            )
        assert err.value.outcome == "auth_error"
        assert err.value.retryable is False
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_unexpected_initial_refresh_error_schedules_next_check_and_soft_deleted_domain_skips_outbox(
    tmp_path: Path,
) -> None:
    from domainsmanager_application.tasks import TaskExecutionPolicy
    from domainsmanager_persistence.models import (
        AppUser,
        DomainRefreshTask,
        ManagedDomain,
        NotificationOutbox,
        NotificationRule,
    )

    db_config = sqlite_database(tmp_path / "refresh-hardening.db")
    await run_migrations(db_config)
    engine = create_engine(db_config)
    sessions = create_session_factory(engine)
    factory = SqlAlchemyUnitOfWorkFactory(sessions)
    now = datetime(2026, 12, 28, tzinfo=UTC)
    user_id = uuid4()
    unexpected_domain_id = uuid4()
    deleted_domain_id = uuid4()
    rule_id = uuid4()
    try:
        async with sessions() as session, session.begin():
            session.add(
                AppUser(
                    id=user_id,
                    username="hardening-user",
                    username_normalized="hardening-user",
                    password_hash="hash",
                    email="hardening@example.test",
                    email_verified_at=now,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                ManagedDomain(
                    id=unexpected_domain_id,
                    user_id=user_id,
                    name_ascii="unexpected-fail.example",
                    name_unicode="unexpected-fail.example",
                    registrable_domain="unexpected-fail.example",
                    public_suffix="example",
                    tld="example",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    next_check_at=None,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                ManagedDomain(
                    id=deleted_domain_id,
                    user_id=user_id,
                    name_ascii="inflight-delete.example",
                    name_unicode="inflight-delete.example",
                    registrable_domain="inflight-delete.example",
                    public_suffix="example",
                    tld="example",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    next_check_at=None,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                NotificationRule(
                    id=rule_id,
                    user_id=user_id,
                    managed_domain_id=None,
                    event_type="domain.query_failed",
                    channel="email",
                    channel_config={},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            session.add(
                DomainRefreshTask(
                    id=uuid4(),
                    user_id=user_id,
                    managed_domain_id=unexpected_domain_id,
                    origin="manual",
                    status="queued",
                    force_refresh=False,
                    attempt_count=0,
                    max_attempts=1,
                    available_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )

        class FailingLookup:
            async def lookup(self, _domains: list[str], *, options: object = None):
                del options
                raise RuntimeError("unexpected crash")

        service = RefreshTaskService(
            unit_of_work=factory,
            lookup=FailingLookup(),  # type: ignore[arg-type]
            clock=lambda: now,
            policy=TaskExecutionPolicy(successful_check_interval=timedelta(days=7)),
        )
        assert await service.run_once("worker-1") is True

        async with sessions() as session:
            domain = await session.get(ManagedDomain, unexpected_domain_id)
            assert domain is not None
            assert domain.next_check_at is not None

        # 模拟任务运行期间域名被软删除后，complete_failure 不应写入僵尸 pending 通知。
        inflight_task_id = uuid4()
        lease_token = uuid4()
        async with sessions() as session, session.begin():
            session.add(
                DomainRefreshTask(
                    id=inflight_task_id,
                    user_id=user_id,
                    managed_domain_id=deleted_domain_id,
                    origin="manual",
                    status="running",
                    force_refresh=False,
                    attempt_count=1,
                    max_attempts=1,
                    available_at=now,
                    lease_token=lease_token,
                    lease_owner="worker-1",
                    lease_until=now + timedelta(minutes=5),
                    created_at=now,
                    updated_at=now,
                )
            )
            deleted_domain = await session.get(ManagedDomain, deleted_domain_id)
            assert deleted_domain is not None
            deleted_domain.deleted_at = now

        async with factory() as uow:
            await uow.tasks.complete_failure(
                inflight_task_id,
                lease_token,
                now,
                15,
                "unexpected_response",
                "boom",
            )
            await uow.commit()

        async with sessions() as session:
            zombie_rows = (
                (
                    await session.execute(
                        select(NotificationOutbox).where(
                            NotificationOutbox.managed_domain_id == deleted_domain_id
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert zombie_rows == []
    finally:
        await engine.dispose()


def test_lifespan_rejects_multi_worker_without_auth_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    app = create_app(
        Settings(
            _env_file=None,
            database_type="sqlite",
            database_path=str(tmp_path / "multi-worker-secrets.db"),
            rate_limit_backend="redis",
            rate_limit_redis_url="redis://127.0.0.1:6379/0",
            migrate_on_startup=False,
        )
    )
    with (
        pytest.raises(RuntimeError, match="DOMAINSMANAGER_JWT_SECRET_KEY"),
        TestClient(app),
    ):
        pass


@pytest.mark.asyncio
@pytest.mark.api
async def test_admin_settings_validate_turnstile_keys_site_url_and_smtp_from(
    tmp_path: Path,
) -> None:
    database = tmp_path / "settings-validation.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    client = TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(database),
                jwt_secret_key="x",
                refresh_token_pepper="y",
                bootstrap_admin_username="cfg-admin",
                bootstrap_admin_password="Password123!",
            )
        )
    )
    with client:
        login = client.post(
            "/api/v1/auth/login",
            data={"username": "cfg-admin", "password": "Password123!"},
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}

        # 未配置 Turnstile 密钥时禁止启用 turnstile 模式，防止全局锁死登录。
        no_keys = client.put(
            "/api/v1/admin/settings/anti_bot_mode",
            json={"value": "turnstile"},
            headers={**headers, "If-Match": "0"},
        )
        assert no_keys.status_code == 422

        with_keys = client.put(
            "/api/v1/admin/settings",
            json={
                "settings": [
                    {"key": "anti_bot_mode", "version": 0, "value": "turnstile"},
                    {"key": "turnstile_site_key", "version": 0, "value": "site-key"},
                    {"key": "turnstile_secret_key", "version": 0, "value": "sec-key"},
                ]
            },
            headers=headers,
        )
        assert with_keys.status_code == 200

        # 非法 site_url 应在保存时直接拒绝。
        bad_url = client.put(
            "/api/v1/admin/settings/site_url",
            json={"value": "example.com"},
            headers={**headers, "If-Match": "0"},
        )
        assert bad_url.status_code == 422

        bad_query_url = client.put(
            "/api/v1/admin/settings/site_url",
            json={"value": "https://example.com?x=1"},
            headers={**headers, "If-Match": "0"},
        )
        assert bad_query_url.status_code == 422

        good_url = client.put(
            "/api/v1/admin/settings/site_url",
            json={"value": "https://console.example.com"},
            headers={**headers, "If-Match": "0"},
        )
        assert good_url.status_code == 200

        # 非法 smtp_from 应在保存时拒绝，合法地址或清空允许保存。
        bad_from = client.put(
            "/api/v1/admin/settings/smtp_from",
            json={"value": "not-an-email"},
            headers={**headers, "If-Match": "0"},
        )
        assert bad_from.status_code == 422

        good_from = client.put(
            "/api/v1/admin/settings/smtp_from",
            json={"value": "noreply@example.com"},
            headers={**headers, "If-Match": "0"},
        )
        assert good_from.status_code == 200
