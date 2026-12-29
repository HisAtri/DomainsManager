from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from domainsmanager_api.cleanup import CleanupResult, run_cleanup
from domainsmanager_persistence.db import (
    create_engine,
    create_session_factory,
    run_migrations,
)
from domainsmanager_persistence.models import AppUser, AuthSession, SecurityAuditEvent
from tests.database import sqlite_database


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cleanup_is_dry_run_until_apply(tmp_path) -> None:
    database = sqlite_database(tmp_path / "cleanup.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    before = datetime(2026, 1, 2, tzinfo=UTC)
    user_id = uuid4()
    expired_session_id = uuid4()
    active_session_id = uuid4()
    try:
        async with sessions.begin() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="cleanup-user",
                    username_normalized="cleanup-user",
                    password_hash="hash",
                    password_changed_at=before,
                    created_at=before,
                    updated_at=before,
                )
            )
            session.add_all(
                [
                    AuthSession(
                        id=expired_session_id,
                        user_id=user_id,
                        created_at=before - timedelta(days=3),
                        last_seen_at=before - timedelta(days=3),
                        absolute_expires_at=before - timedelta(days=1),
                    ),
                    AuthSession(
                        id=active_session_id,
                        user_id=user_id,
                        created_at=before,
                        last_seen_at=before,
                        absolute_expires_at=before + timedelta(days=1),
                    ),
                    SecurityAuditEvent(
                        id=uuid4(),
                        actor_user_id=user_id,
                        event_type="old_event",
                        event_metadata={},
                        occurred_at=before - timedelta(days=1),
                    ),
                    SecurityAuditEvent(
                        id=uuid4(),
                        actor_user_id=user_id,
                        event_type="new_event",
                        event_metadata={},
                        occurred_at=before,
                    ),
                ]
            )

        dry_run = await run_cleanup(
            sessions, before=before, targets=("sessions", "audit"), apply=False
        )
        assert dry_run == [CleanupResult("sessions", 1), CleanupResult("audit", 1)]

        applied = await run_cleanup(
            sessions, before=before, targets=("sessions", "audit"), apply=True
        )
        assert applied == dry_run
        async with sessions() as session:
            assert await session.get(AuthSession, expired_session_id) is None
            assert await session.get(AuthSession, active_session_id) is not None
            events = (
                (await session.execute(select(SecurityAuditEvent.event_type)))
                .scalars()
                .all()
            )
            assert events == ["new_event"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cleanup_protects_active_outbox_and_expiration_dedup_and_adds_new_targets(
    tmp_path,
) -> None:
    from domainsmanager_persistence.models import (
        AntiBotEscapeToken,
        DomainCheck,
        DomainRefreshTask,
        EndpointRequestGate,
        ManagedDomain,
        NotificationOutbox,
        NotificationRule,
    )

    database = sqlite_database(tmp_path / "cleanup-guards.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    now = datetime(2026, 12, 28, tzinfo=UTC)
    before = now - timedelta(days=1)
    old_ts = now - timedelta(days=10)
    user_id, active_domain_id, expired_domain_id, rule_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    active_check_id, free_check_id, latest_expired_check_id, task_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    active_dedup_outbox_id, expired_outbox_id, pending_outbox_id = (
        uuid4(),
        uuid4(),
        uuid4(),
    )
    expired_escape_id, active_escape_id = uuid4(), uuid4()
    try:
        async with sessions.begin() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="guard-user",
                    username_normalized="guard-user",
                    password_hash="hash",
                    password_changed_at=old_ts,
                    created_at=old_ts,
                    updated_at=old_ts,
                )
            )
            await session.flush()
            session.add_all(
                [
                    ManagedDomain(
                        id=active_domain_id,
                        user_id=user_id,
                        name_ascii="still-active.com",
                        name_unicode="still-active.com",
                        registrable_domain="still-active.com",
                        public_suffix="com",
                        tld="com",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=True,
                        registrar_expires_at=now + timedelta(days=10),
                        version=1,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                    ManagedDomain(
                        id=expired_domain_id,
                        user_id=user_id,
                        name_ascii="already-expired.com",
                        name_unicode="already-expired.com",
                        registrable_domain="already-expired.com",
                        public_suffix="com",
                        tld="com",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=True,
                        registrar_expires_at=now - timedelta(days=5),
                        version=1,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                ]
            )
            await session.flush()
            session.add(
                NotificationRule(
                    id=rule_id,
                    user_id=user_id,
                    event_type="domain.expiration_warning",
                    days_before=30,
                    channel="webhook",
                    webhook_name="Hook",
                    channel_config={"webhook_url": "https://hooks.example.test"},
                    is_enabled=True,
                    created_at=old_ts,
                    updated_at=old_ts,
                )
            )
            await session.flush()
            session.add_all(
                [
                    DomainCheck(
                        id=active_check_id,
                        managed_domain_id=active_domain_id,
                        checked_at=old_ts,
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=old_ts,
                    ),
                    DomainCheck(
                        id=free_check_id,
                        managed_domain_id=expired_domain_id,
                        checked_at=old_ts,
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=old_ts,
                    ),
                    # 为未删除域名保留一条更新的成功检查，确保较早的历史成功检查可被正常回收，而最新快照仍受保护。
                    DomainCheck(
                        id=latest_expired_check_id,
                        managed_domain_id=expired_domain_id,
                        checked_at=old_ts + timedelta(hours=1),
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=old_ts + timedelta(hours=1),
                    ),
                ]
            )
            await session.flush()
            session.add(
                DomainRefreshTask(
                    id=task_id,
                    user_id=user_id,
                    managed_domain_id=expired_domain_id,
                    status="success",
                    origin="manual",
                    force_refresh=False,
                    attempt_count=1,
                    max_attempts=5,
                    available_at=old_ts,
                    completed_at=old_ts,
                    domain_check_id=free_check_id,
                    created_at=old_ts,
                    updated_at=old_ts,
                )
            )
            session.add_all(
                [
                    NotificationOutbox(
                        id=active_dedup_outbox_id,
                        notification_rule_id=rule_id,
                        managed_domain_id=active_domain_id,
                        domain_check_id=active_check_id,
                        deduplication_key="dedup:active",
                        event_type="domain.expiration_warning",
                        payload={"type": "domain.expiration_warning"},
                        status="sent",
                        attempt_count=1,
                        available_at=old_ts,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                    NotificationOutbox(
                        id=pending_outbox_id,
                        notification_rule_id=rule_id,
                        managed_domain_id=active_domain_id,
                        domain_check_id=active_check_id,
                        deduplication_key="dedup:pending",
                        event_type="domain.status_changed",
                        payload={"type": "domain.status_changed"},
                        status="pending",
                        attempt_count=0,
                        available_at=old_ts,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                    NotificationOutbox(
                        id=expired_outbox_id,
                        notification_rule_id=rule_id,
                        managed_domain_id=expired_domain_id,
                        domain_check_id=free_check_id,
                        deduplication_key="dedup:expired",
                        event_type="domain.expiration_warning",
                        payload={"type": "domain.expiration_warning"},
                        status="sent",
                        attempt_count=1,
                        available_at=old_ts,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                ]
            )
            session.add_all(
                [
                    AntiBotEscapeToken(
                        id=expired_escape_id,
                        kind="one_time_emergency",
                        token_hash="a" * 64,
                        expires_at=old_ts,
                        created_at=old_ts,
                    ),
                    AntiBotEscapeToken(
                        id=active_escape_id,
                        kind="persistent_admin",
                        token_hash="b" * 64,
                        token_value="secret-val",
                        target_user_id=user_id,
                        created_at=now,
                    ),
                    EndpointRequestGate(
                        protocol="rdap",
                        endpoint="https://rdap.example.test/",
                        blocked_until=old_ts,
                        failure_count=1,
                        updated_at=old_ts,
                    ),
                ]
            )

        # 刻意将 checks 放在参数最前，验证拓扑序（tasks -> notifications -> checks）与真实 rowcount 计数。
        results = await run_cleanup(
            sessions,
            before=before,
            targets=(
                "checks",
                "notifications",
                "tasks",
                "escape_tokens",
                "endpoint_gates",
            ),
            apply=True,
            now=now,
        )
        by_target = {r.target: r.count for r in results}
        assert by_target == {
            "tasks": 1,
            "notifications": 1,
            "checks": 1,
            "escape_tokens": 1,
            "endpoint_gates": 1,
        }

        async with sessions() as session:
            # 未过期域名的到期预警去重键、pending 通知及其引用 check 必须全部保留。
            assert (
                await session.get(NotificationOutbox, active_dedup_outbox_id)
                is not None
            )
            assert await session.get(NotificationOutbox, pending_outbox_id) is not None
            assert await session.get(DomainCheck, active_check_id) is not None
            assert await session.get(AntiBotEscapeToken, active_escape_id) is not None
            # 已过期项均已清除；未删除域名的最新成功检查快照仍保留。
            assert await session.get(NotificationOutbox, expired_outbox_id) is None
            assert await session.get(DomainCheck, free_check_id) is None
            assert await session.get(DomainCheck, latest_expired_check_id) is not None
            assert await session.get(AntiBotEscapeToken, expired_escape_id) is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cleanup_preserves_latest_success_check_for_active_domains(
    tmp_path,
) -> None:
    from domainsmanager_persistence.models import DomainCheck, ManagedDomain

    database = sqlite_database(tmp_path / "cleanup-latest-success.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    now = datetime(2026, 12, 30, tzinfo=UTC)
    before = now - timedelta(days=1)
    old_ts = now - timedelta(days=30)
    user_id = uuid4()
    active_domain_id, deleted_domain_id = uuid4(), uuid4()
    older_success_id, latest_success_id, deleted_success_id = (
        uuid4(),
        uuid4(),
        uuid4(),
    )
    try:
        async with sessions.begin() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="latest-check-user",
                    username_normalized="latest-check-user",
                    password_hash="hash",
                    password_changed_at=old_ts,
                    created_at=old_ts,
                    updated_at=old_ts,
                )
            )
            await session.flush()
            session.add_all(
                [
                    ManagedDomain(
                        id=active_domain_id,
                        user_id=user_id,
                        name_ascii="active-keep.com",
                        name_unicode="active-keep.com",
                        registrable_domain="active-keep.com",
                        public_suffix="com",
                        tld="com",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=True,
                        version=1,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                    ManagedDomain(
                        id=deleted_domain_id,
                        user_id=user_id,
                        name_ascii="deleted-clean.com",
                        name_unicode="deleted-clean.com",
                        registrable_domain="deleted-clean.com",
                        public_suffix="com",
                        tld="com",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=False,
                        deleted_at=old_ts,
                        version=1,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    DomainCheck(
                        id=older_success_id,
                        managed_domain_id=active_domain_id,
                        checked_at=old_ts,
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=old_ts,
                    ),
                    DomainCheck(
                        id=latest_success_id,
                        managed_domain_id=active_domain_id,
                        checked_at=old_ts + timedelta(days=2),
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=old_ts + timedelta(days=2),
                    ),
                    DomainCheck(
                        id=deleted_success_id,
                        managed_domain_id=deleted_domain_id,
                        checked_at=old_ts,
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=old_ts,
                    ),
                ]
            )

        results = await run_cleanup(
            sessions, before=before, targets=("checks",), apply=True, now=now
        )
        assert results[0].count == 2

        async with sessions() as session:
            # 活跃域名的最新成功快照必须保留，较早的历史快照与软删域名的快照正常清理。
            assert await session.get(DomainCheck, latest_success_id) is not None
            assert await session.get(DomainCheck, older_success_id) is None
            assert await session.get(DomainCheck, deleted_success_id) is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cleanup_protects_grace_period_expiration_dedup_from_duplicate_warning(
    tmp_path,
) -> None:
    from domainsmanager_persistence.models import (
        DomainCheck,
        ManagedDomain,
        NotificationOutbox,
        NotificationRule,
    )
    from domainsmanager_persistence.tasks import SqlAlchemyTaskRepository

    database = sqlite_database(tmp_path / "cleanup-grace-period.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    now = datetime(2026, 12, 30, tzinfo=UTC)
    before = now - timedelta(days=1)
    old_ts = now - timedelta(days=10)
    registrar_expired_at = now - timedelta(days=5)
    user_id, rule_id = uuid4(), uuid4()
    grace_domain_id, expired_domain_id = uuid4(), uuid4()
    grace_check_id, expired_check_id = uuid4(), uuid4()
    grace_outbox_id, expired_outbox_id = uuid4(), uuid4()
    try:
        async with sessions.begin() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="grace-cleanup-user",
                    username_normalized="grace-cleanup-user",
                    password_hash="hash",
                    password_changed_at=old_ts,
                    created_at=old_ts,
                    updated_at=old_ts,
                )
            )
            await session.flush()
            session.add_all(
                [
                    ManagedDomain(
                        id=grace_domain_id,
                        user_id=user_id,
                        name_ascii="in-grace.com",
                        name_unicode="in-grace.com",
                        registrable_domain="in-grace.com",
                        public_suffix="com",
                        tld="com",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=True,
                        expiration_status="grace_period",
                        registrar_expires_at=registrar_expired_at,
                        registry_expires_at=now + timedelta(days=25),
                        version=1,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                    ManagedDomain(
                        id=expired_domain_id,
                        user_id=user_id,
                        name_ascii="truly-expired.com",
                        name_unicode="truly-expired.com",
                        registrable_domain="truly-expired.com",
                        public_suffix="com",
                        tld="com",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=True,
                        expiration_status="expired",
                        registrar_expires_at=registrar_expired_at,
                        registry_expires_at=now - timedelta(days=1),
                        version=1,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                ]
            )
            await session.flush()
            session.add(
                NotificationRule(
                    id=rule_id,
                    user_id=user_id,
                    event_type="domain.expiration_warning",
                    days_before=30,
                    channel="webhook",
                    webhook_name="Hook",
                    channel_config={"webhook_url": "https://hooks.example.test"},
                    is_enabled=True,
                    created_at=old_ts,
                    updated_at=old_ts,
                )
            )
            await session.flush()
            session.add_all(
                [
                    DomainCheck(
                        id=grace_check_id,
                        managed_domain_id=grace_domain_id,
                        checked_at=old_ts,
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=old_ts,
                    ),
                    DomainCheck(
                        id=expired_check_id,
                        managed_domain_id=expired_domain_id,
                        checked_at=old_ts,
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=old_ts,
                    ),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    NotificationOutbox(
                        id=grace_outbox_id,
                        notification_rule_id=rule_id,
                        managed_domain_id=grace_domain_id,
                        domain_check_id=grace_check_id,
                        deduplication_key=(
                            f"{rule_id}:{grace_domain_id}:{registrar_expired_at.date()}:30"
                        ),
                        event_type="domain.expiration_warning",
                        payload={"type": "domain.expiration_warning"},
                        status="sent",
                        attempt_count=1,
                        available_at=old_ts,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                    NotificationOutbox(
                        id=expired_outbox_id,
                        notification_rule_id=rule_id,
                        managed_domain_id=expired_domain_id,
                        domain_check_id=expired_check_id,
                        deduplication_key=(
                            f"{rule_id}:{expired_domain_id}:{registrar_expired_at.date()}:30"
                        ),
                        event_type="domain.expiration_warning",
                        payload={"type": "domain.expiration_warning"},
                        status="sent",
                        attempt_count=1,
                        available_at=old_ts,
                        created_at=old_ts,
                        updated_at=old_ts,
                    ),
                ]
            )

        results = await run_cleanup(
            sessions, before=before, targets=("notifications",), apply=True, now=now
        )
        assert results == [CleanupResult("notifications", 1)]

        async with sessions.begin() as session:
            assert await session.get(NotificationOutbox, grace_outbox_id) is not None
            assert await session.get(NotificationOutbox, expired_outbox_id) is None
            # 清理后下一轮到期预警扫描不应为宽限期域名重复入队。
            enqueued = await SqlAlchemyTaskRepository(
                session
            ).enqueue_due_expiration_warnings(now, limit=10)
            assert enqueued == 0
    finally:
        await engine.dispose()
