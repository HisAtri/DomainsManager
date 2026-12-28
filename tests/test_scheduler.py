from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from domainsmanager_application.auth import UserRecord
from domainsmanager_application.domains import ManagedDomainRecord
from domainsmanager_application.scheduler import DomainSchedulerService, SchedulerPolicy
from domainsmanager_application.tasks import RefreshTaskRecord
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


@pytest.mark.asyncio
async def test_scheduler_enqueues_due_domains_once(tmp_path: Path) -> None:
    database = sqlite_database(tmp_path / "scheduler.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now = datetime(2026, 8, 24, tzinfo=UTC)
    due_domain_id = uuid4()
    disabled_domain_id = uuid4()
    user_id = uuid4()
    try:
        async with factory() as uow:
            await uow.users.add(
                UserRecord(
                    id=user_id,
                    username="scheduler-user",
                    username_normalized="scheduler-user",
                    password_hash="hash",
                    email=None,
                    role="user",
                    preferences={},
                    is_active=True,
                    banned_at=None,
                    password_changed_at=now,
                    last_login_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            for domain_id, name, monitor_enabled in (
                (due_domain_id, "example.com", True),
                (disabled_domain_id, "example.net", False),
            ):
                await uow.domains.add(
                    ManagedDomainRecord(
                        id=domain_id,
                        user_id=user_id,
                        name_ascii=name,
                        name_unicode=name,
                        registrable_domain=name,
                        public_suffix="com",
                        tld="com",
                        monitor_enabled=monitor_enabled,
                        renewal_mode=None,
                        notes=None,
                        expires_at=None,
                        last_check_at=None,
                        last_outcome=None,
                        version=1,
                        created_at=now,
                        updated_at=now,
                        deleted_at=None,
                    )
                )
            await uow.commit()
        async with engine.begin() as connection:
            await connection.execute(
                update(ManagedDomain)
                .where(ManagedDomain.id.in_((due_domain_id, disabled_domain_id)))
                .values(next_check_at=now - timedelta(minutes=1))
            )

        scheduler = DomainSchedulerService(
            unit_of_work=factory,
            clock=lambda: now,
            policy=SchedulerPolicy(check_interval=timedelta(hours=12), batch_size=10),
        )
        assert await scheduler.run_once() == 1
        assert await scheduler.run_once() == 0

        async with engine.connect() as connection:
            tasks = (
                await connection.execute(
                    select(
                        DomainRefreshTask.managed_domain_id, DomainRefreshTask.status
                    ).order_by(DomainRefreshTask.created_at)
                )
            ).all()
            due_next_check = await connection.scalar(
                select(ManagedDomain.next_check_at).where(
                    ManagedDomain.id == due_domain_id
                )
            )
            disabled_next_check = await connection.scalar(
                select(ManagedDomain.next_check_at).where(
                    ManagedDomain.id == disabled_domain_id
                )
            )
        assert len(tasks) == 1
        assert tasks[0].managed_domain_id == due_domain_id
        assert tasks[0].status == "queued"
        if due_next_check is not None and due_next_check.tzinfo is None:
            due_next_check = due_next_check.replace(tzinfo=UTC)
        if disabled_next_check is not None and disabled_next_check.tzinfo is None:
            disabled_next_check = disabled_next_check.replace(tzinfo=UTC)
        assert due_next_check == now - timedelta(minutes=1) + timedelta(hours=12)
        assert disabled_next_check == now - timedelta(minutes=1)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_scheduler_spreads_restart_backlog_and_delays_scheduled_task(
    tmp_path: Path,
) -> None:
    database = sqlite_database(tmp_path / "scheduler-spread.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now = datetime(2026, 9, 6, tzinfo=UTC)
    user_id = uuid4()
    domain_ids = [uuid4(), uuid4()]
    try:
        async with factory() as uow:
            await uow.users.add(
                UserRecord(
                    id=user_id,
                    username="spread-user",
                    username_normalized="spread-user",
                    password_hash="hash",
                    email=None,
                    role="user",
                    preferences={},
                    is_active=True,
                    banned_at=None,
                    password_changed_at=now,
                    last_login_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            for domain_id, name in zip(
                domain_ids, ("example.com", "example.net"), strict=True
            ):
                await uow.domains.add(
                    ManagedDomainRecord(
                        id=domain_id,
                        user_id=user_id,
                        name_ascii=name,
                        name_unicode=name,
                        registrable_domain=name,
                        public_suffix=name.rsplit(".", 1)[1],
                        tld=name.rsplit(".", 1)[1],
                        monitor_enabled=True,
                        renewal_mode=None,
                        notes=None,
                        expires_at=None,
                        last_check_at=None,
                        last_outcome=None,
                        version=1,
                        created_at=now,
                        updated_at=now,
                        deleted_at=None,
                    )
                )
            await uow.tasks.add(
                RefreshTaskRecord(
                    id=uuid4(),
                    user_id=user_id,
                    domain_id=domain_ids[0],
                    domain_name="example.com",
                    status="queued",
                    force_refresh=False,
                    attempt_count=0,
                    created_at=now,
                    updated_at=now,
                    started_at=None,
                    completed_at=None,
                    check_id=None,
                    error_code=None,
                    error_message=None,
                    available_at=now,
                    origin="scheduled",
                ),
                "schedule:existing",
                "fingerprint",
                now + timedelta(days=7),
            )
            await uow.commit()
        async with engine.begin() as connection:
            await connection.execute(
                update(ManagedDomain)
                .where(ManagedDomain.id.in_(domain_ids))
                .values(next_check_at=now - timedelta(days=1))
            )

        offsets = iter((60, 604_800))
        scheduler = DomainSchedulerService(
            unit_of_work=factory,
            clock=lambda: now,
            policy=SchedulerPolicy(check_interval=timedelta(days=7), batch_size=100),
            random_offset_seconds=lambda _: next(offsets),
        )
        assert await scheduler.spread_overdue() == 2
        assert await scheduler.run_once() == 0

        async with engine.connect() as connection:
            schedules = dict(
                (
                    await connection.execute(
                        select(ManagedDomain.id, ManagedDomain.next_check_at).where(
                            ManagedDomain.id.in_(domain_ids)
                        )
                    )
                ).all()
            )
            task_available_at = await connection.scalar(
                select(DomainRefreshTask.available_at).where(
                    DomainRefreshTask.managed_domain_id == domain_ids[0]
                )
            )
        sqlite_now = now.replace(tzinfo=None)
        assert set(schedules.values()) == {
            sqlite_now + timedelta(seconds=60),
            sqlite_now + timedelta(days=7),
        }
        assert task_available_at == schedules[domain_ids[0]]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_spread_overdue_ignores_freshly_queued_scheduled_tasks(
    tmp_path: Path,
) -> None:
    database = sqlite_database(tmp_path / "scheduler-fresh.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now = datetime(2026, 9, 6, tzinfo=UTC)
    user_id, domain_id = uuid4(), uuid4()
    try:
        async with factory() as uow:
            await uow.users.add(
                UserRecord(
                    id=user_id,
                    username="fresh-user",
                    username_normalized="fresh-user",
                    password_hash="hash",
                    email=None,
                    role="user",
                    preferences={},
                    is_active=True,
                    banned_at=None,
                    password_changed_at=now,
                    last_login_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            await uow.domains.add(
                ManagedDomainRecord(
                    id=domain_id,
                    user_id=user_id,
                    name_ascii="fresh.com",
                    name_unicode="fresh.com",
                    registrable_domain="fresh.com",
                    public_suffix="com",
                    tld="com",
                    monitor_enabled=True,
                    renewal_mode=None,
                    notes=None,
                    expires_at=None,
                    last_check_at=None,
                    last_outcome=None,
                    version=1,
                    created_at=now,
                    updated_at=now,
                    deleted_at=None,
                )
            )
            await uow.tasks.add(
                RefreshTaskRecord(
                    id=uuid4(),
                    user_id=user_id,
                    domain_id=domain_id,
                    domain_name="fresh.com",
                    status="queued",
                    force_refresh=False,
                    attempt_count=0,
                    created_at=now - timedelta(seconds=30),
                    updated_at=now - timedelta(seconds=30),
                    started_at=None,
                    completed_at=None,
                    check_id=None,
                    error_code=None,
                    error_message=None,
                    available_at=now - timedelta(seconds=30),
                    origin="scheduled",
                ),
                "schedule:fresh",
                "fingerprint",
                now + timedelta(days=7),
            )
            await uow.commit()
        async with engine.begin() as connection:
            await connection.execute(
                update(ManagedDomain)
                .where(ManagedDomain.id == domain_id)
                .values(next_check_at=now + timedelta(days=7))
            )

        scheduler = DomainSchedulerService(
            unit_of_work=factory,
            clock=lambda: now,
            policy=SchedulerPolicy(check_interval=timedelta(days=7), batch_size=100),
            random_offset_seconds=lambda upper: upper,
        )
        assert await scheduler.spread_overdue() == 0
        async with engine.connect() as connection:
            available_at = await connection.scalar(
                select(DomainRefreshTask.available_at).where(
                    DomainRefreshTask.managed_domain_id == domain_id
                )
            )
        assert available_at == (now - timedelta(seconds=30)).replace(tzinfo=None)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_scheduler_enqueues_expiration_warnings_independent_of_refresh_interval(
    tmp_path: Path,
) -> None:
    """即使 days_before 小于 7 天刷新间隔且尚未到下次刷新时间，调度器也应准时生成到期提醒。"""
    database = sqlite_database(tmp_path / "scheduler-exp.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    factory = SqlAlchemyUnitOfWorkFactory(sessions)
    now = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)
    user_id = uuid4()
    domain_id = uuid4()
    rule_id = uuid4()
    check_id = uuid4()
    try:
        async with factory() as uow:
            await uow.users.add(
                UserRecord(
                    id=user_id,
                    username="exp-user",
                    username_normalized="exp-user",
                    password_hash="hash",
                    email="exp@example.com",
                    role="user",
                    preferences={},
                    is_active=True,
                    banned_at=None,
                    password_changed_at=now,
                    last_login_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            await uow.domains.add(
                ManagedDomainRecord(
                    id=domain_id,
                    user_id=user_id,
                    name_ascii="expiring-soon.example",
                    name_unicode="expiring-soon.example",
                    registrable_domain="expiring-soon.example",
                    public_suffix="example",
                    tld="example",
                    monitor_enabled=True,
                    renewal_mode=None,
                    notes=None,
                    expires_at=now + timedelta(days=2),
                    last_check_at=now - timedelta(days=2),
                    last_outcome="success",
                    version=1,
                    created_at=now - timedelta(days=10),
                    updated_at=now - timedelta(days=2),
                    deleted_at=None,
                )
            )
            await uow.commit()
        async with sessions.begin() as session:
            # 距下次 7 天定时刷新还有 5 天，但距离域名到期仅剩 2 天（已进入 days_before=3 告警窗口）。
            await session.execute(
                update(ManagedDomain)
                .where(ManagedDomain.id == domain_id)
                .values(
                    registrar_expires_at=now + timedelta(days=2),
                    expiration_status="active",
                    next_check_at=now + timedelta(days=5),
                )
            )
            session.add(
                DomainCheck(
                    id=check_id,
                    managed_domain_id=domain_id,
                    checked_at=now - timedelta(days=2),
                    duration_ms=25,
                    outcome="success",
                    changed_fields=[],
                    is_stale=False,
                    created_at=now - timedelta(days=2),
                )
            )
            session.add(
                NotificationRule(
                    id=rule_id,
                    user_id=user_id,
                    managed_domain_id=None,
                    event_type="domain.expiration_warning",
                    days_before=3,
                    channel="email",
                    channel_config={},
                    is_enabled=True,
                    created_at=now - timedelta(days=5),
                    updated_at=now - timedelta(days=5),
                )
            )

        scheduler = DomainSchedulerService(
            unit_of_work=factory,
            clock=lambda: now,
            policy=SchedulerPolicy(check_interval=timedelta(days=7), batch_size=50),
        )
        # 无需触发刷新任务，但应生成 1 条到期预警 Outbox，返回值需计入预警数以触发周期日志与继续消化积压。
        assert await scheduler.run_once() == 1
        # 重复运行应幂等去重，不再新增
        assert await scheduler.run_once() == 0

        async with sessions() as session:
            rows = (await session.execute(select(NotificationOutbox))).scalars().all()
        assert len(rows) == 1
        assert rows[0].event_type == "domain.expiration_warning"
        assert rows[0].managed_domain_id == domain_id
        assert rows[0].payload["data"]["domain"] == "expiring-soon.example"
        assert rows[0].payload["data"]["days_before"] == 3
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_scheduler_expiration_warning_dedup_chunks_large_candidate_sets_on_sqlite(
    tmp_path: Path,
) -> None:
    database = sqlite_database(tmp_path / "scheduler-large-warnings.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    factory = SqlAlchemyUnitOfWorkFactory(sessions)
    now = datetime(2026, 12, 28, tzinfo=UTC)
    user_id = uuid4()
    rule_id = uuid4()
    try:
        async with sessions() as session, session.begin():
            session.add(
                AppUser(
                    id=user_id,
                    username="bulk-warn",
                    username_normalized="bulk-warn",
                    password_hash="hash",
                    email="bulk@example.test",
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
                NotificationRule(
                    id=rule_id,
                    user_id=user_id,
                    managed_domain_id=None,
                    event_type="domain.expiration_warning",
                    days_before=7,
                    channel="email",
                    channel_config={},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            # 构造超过 SQLite 单次 IN 变量上限（999）的 1050 个候选域名，验证分片查询不会触发 OperationalError。
            first_domain_ids: list = []
            for index in range(1050):
                domain_id = uuid4()
                name = f"bulk-{index}.example"
                session.add(
                    ManagedDomain(
                        id=domain_id,
                        user_id=user_id,
                        name_ascii=name,
                        name_unicode=name,
                        registrable_domain=name,
                        public_suffix="example",
                        tld="example",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=True,
                        registrar_expires_at=now + timedelta(days=2),
                        expiration_status="active",
                        next_check_at=now + timedelta(days=5),
                        version=1,
                        created_at=now,
                        updated_at=now,
                    )
                )
                if index < 10:
                    first_domain_ids.append(domain_id)
            await session.flush()
            for domain_id in first_domain_ids:
                session.add(
                    DomainCheck(
                        id=uuid4(),
                        managed_domain_id=domain_id,
                        checked_at=now - timedelta(days=1),
                        duration_ms=20,
                        outcome="success",
                        changed_fields=[],
                        is_stale=False,
                        created_at=now - timedelta(days=1),
                    )
                )

        async with factory() as uow:
            enqueued = await uow.tasks.enqueue_due_expiration_warnings(now, limit=5)
            await uow.commit()
        assert enqueued == 5
    finally:
        await engine.dispose()
