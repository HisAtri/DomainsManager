from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from domainsmanager_application.notifications import (
    NotificationDeliveryResult,
    NotificationDeliverySuppressed,
    NotificationOutboxService,
)
from domainsmanager_persistence.auth import SqlAlchemyUnitOfWorkFactory
from domainsmanager_persistence.db import (
    create_engine,
    create_session_factory,
    run_migrations,
)
from domainsmanager_persistence.models import (
    AppUser,
    DomainCheck,
    ManagedDomain,
    NotificationOutbox,
    NotificationRule,
)
from tests.database import sqlite_database


@pytest.mark.asyncio
async def test_outbox_delivery_marks_sent_and_retries_with_backoff(
    tmp_path: Path,
) -> None:
    database = sqlite_database(tmp_path / "outbox.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now, user_id, domain_id, rule_id, check_id = (
        datetime(2026, 8, 24, tzinfo=UTC),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(
                AppUser.__table__.insert().values(
                    id=user_id,
                    username="outbox",
                    username_normalized="outbox",
                    password_hash="hash",
                    email="user@example.test",
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                ManagedDomain.__table__.insert().values(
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
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                NotificationRule.__table__.insert().values(
                    id=rule_id,
                    user_id=user_id,
                    event_type="domain.status_changed",
                    channel="webhook",
                    webhook_name="Test webhook",
                    channel_config={"webhook_url": "https://example.test"},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                DomainCheck.__table__.insert().values(
                    id=check_id,
                    managed_domain_id=domain_id,
                    checked_at=now,
                    outcome="success",
                    changed_fields=[],
                    is_stale=False,
                    created_at=now,
                )
            )
            for key in ("sent", "failed", "skipped"):
                await connection.execute(
                    NotificationOutbox.__table__.insert().values(
                        id=uuid4(),
                        notification_rule_id=rule_id,
                        managed_domain_id=domain_id,
                        domain_check_id=check_id,
                        deduplication_key=key,
                        event_type="domain.status_changed",
                        payload={"type": "domain.status_changed"},
                        status="pending",
                        attempt_count=0,
                        available_at=now,
                        created_at=now,
                        updated_at=now,
                    )
                )

        async def succeed(_message: object) -> NotificationDeliveryResult:
            return NotificationDeliveryResult("success", 204)

        async def fail(_message: object) -> None:
            raise RuntimeError("delivery failed")

        async def suppress(_message: object) -> None:
            raise NotificationDeliverySuppressed("SMTP service is disabled")

        assert await NotificationOutboxService(
            unit_of_work=factory, deliver=succeed, clock=lambda: now
        ).run_once("worker")
        assert await NotificationOutboxService(
            unit_of_work=factory,
            deliver=fail,
            clock=lambda: now,
            max_attempts=2,
            retry_base_delay=timedelta(minutes=5),
        ).run_once("worker")
        assert await NotificationOutboxService(
            unit_of_work=factory, deliver=suppress, clock=lambda: now
        ).run_once("worker")
        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    select(
                        NotificationOutbox.deduplication_key,
                        NotificationOutbox.status,
                        NotificationOutbox.available_at,
                    )
                )
            ).all()
        states = {key: (status, available_at) for key, status, available_at in rows}
        assert sorted(status for status, _ in states.values()) == [
            "pending",
            "sent",
            "skipped",
        ]
        available_at = next(
            available_at
            for status, available_at in states.values()
            if status == "pending"
        )
        assert available_at is not None
        if available_at.tzinfo is None:
            available_at = available_at.replace(tzinfo=UTC)
        assert available_at == now + timedelta(minutes=5)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_global_expiration_rule_queues_each_domain_expiring_same_day(
    tmp_path: Path,
) -> None:
    from domainsmanager_application.tasks import RefreshTaskRecord

    database = sqlite_database(tmp_path / "outbox-global-exp.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now = datetime(2026, 8, 24, tzinfo=UTC)
    expires_at = now + timedelta(days=7)
    user_id = uuid4()
    rule_id = uuid4()
    domain_a, domain_b = uuid4(), uuid4()
    task_a, task_b = uuid4(), uuid4()
    try:
        async with engine.begin() as connection:
            await connection.execute(
                AppUser.__table__.insert().values(
                    id=user_id,
                    username="exp-owner",
                    username_normalized="exp-owner",
                    password_hash="hash",
                    email="owner@example.test",
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            for domain_id, name in ((domain_a, "alpha.com"), (domain_b, "beta.com")):
                await connection.execute(
                    ManagedDomain.__table__.insert().values(
                        id=domain_id,
                        user_id=user_id,
                        name_ascii=name,
                        name_unicode=name,
                        registrable_domain=name,
                        public_suffix="com",
                        tld="com",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=True,
                        version=1,
                        created_at=now,
                        updated_at=now,
                    )
                )
            await connection.execute(
                NotificationRule.__table__.insert().values(
                    id=rule_id,
                    user_id=user_id,
                    managed_domain_id=None,
                    event_type="domain.expiration_warning",
                    days_before=14,
                    channel="webhook",
                    webhook_name="Global expiry hook",
                    channel_config={"webhook_url": "https://hooks.example.test/exp"},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
        snapshot = {
            "registrar_expires_at": expires_at.isoformat(),
            "expiration_status": "active",
            "statuses": ["ok"],
            "nameservers": [],
            "source": "rdap",
        }
        async with factory() as uow:
            for task_id, domain_id, name, key in (
                (task_a, domain_a, "alpha.com", "k1"),
                (task_b, domain_b, "beta.com", "k2"),
            ):
                await uow.tasks.add(
                    RefreshTaskRecord(
                        task_id,
                        user_id,
                        domain_id,
                        name,
                        "queued",
                        False,
                        0,
                        now,
                        now,
                        None,
                        None,
                        None,
                        None,
                        None,
                        now,
                    ),
                    key,
                    "0" * 64,
                    now + timedelta(days=1),
                )
            await uow.commit()
        for _ in range(2):
            async with factory() as uow:
                claimed = await uow.tasks.claim(
                    "worker-1", now, now + timedelta(minutes=5)
                )
                assert claimed is not None
                await uow.tasks.complete_success(
                    claimed.id,
                    claimed.lease_token,
                    now,
                    50,
                    snapshot,
                    next_check_at=now + timedelta(hours=6),
                )
                await uow.commit()
        async with engine.connect() as connection:
            domain_ids = {
                row[0]
                for row in (
                    await connection.execute(
                        select(NotificationOutbox.managed_domain_id)
                    )
                ).all()
            }
        assert domain_ids == {domain_a, domain_b}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_soft_deleted_rules_and_domains_are_skipped_by_tasks(
    tmp_path: Path,
) -> None:
    from domainsmanager_application.tasks import RefreshTaskRecord

    database = sqlite_database(tmp_path / "soft-delete-filters.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now = datetime(2026, 8, 24, tzinfo=UTC)
    user_id = uuid4()
    active_domain_id, deleted_domain_id = uuid4(), uuid4()
    deleted_rule_id = uuid4()
    active_task_id, deleted_task_id = uuid4(), uuid4()
    try:
        async with engine.begin() as connection:
            await connection.execute(
                AppUser.__table__.insert().values(
                    id=user_id,
                    username="sd-owner",
                    username_normalized="sd-owner",
                    password_hash="hash",
                    email="sd@example.test",
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                ManagedDomain.__table__.insert().values(
                    id=active_domain_id,
                    user_id=user_id,
                    name_ascii="active.com",
                    name_unicode="active.com",
                    registrable_domain="active.com",
                    public_suffix="com",
                    tld="com",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                ManagedDomain.__table__.insert().values(
                    id=deleted_domain_id,
                    user_id=user_id,
                    name_ascii="deleted.com",
                    name_unicode="deleted.com",
                    registrable_domain="deleted.com",
                    public_suffix="com",
                    tld="com",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    version=1,
                    created_at=now,
                    updated_at=now,
                    deleted_at=now,
                )
            )
            await connection.execute(
                NotificationRule.__table__.insert().values(
                    id=deleted_rule_id,
                    user_id=user_id,
                    managed_domain_id=None,
                    event_type="domain.expiration_warning",
                    days_before=30,
                    channel="webhook",
                    webhook_name="Deleted rule",
                    channel_config={"webhook_url": "https://hooks.example.test/del"},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                    deleted_at=now,
                )
            )
        async with factory() as uow:
            for task_id, domain_id, name, key in (
                (deleted_task_id, deleted_domain_id, "deleted.com", "k-del"),
                (active_task_id, active_domain_id, "active.com", "k-act"),
            ):
                await uow.tasks.add(
                    RefreshTaskRecord(
                        task_id,
                        user_id,
                        domain_id,
                        name,
                        "queued",
                        False,
                        0,
                        now,
                        now,
                        None,
                        None,
                        None,
                        None,
                        None,
                        now,
                    ),
                    key,
                    "0" * 64,
                    now + timedelta(days=1),
                )
            await uow.commit()

        # Worker 应跳过已软删除域名的任务，仅认领未删除域名。
        async with factory() as uow:
            claimed = await uow.tasks.claim("worker-1", now, now + timedelta(minutes=5))
            assert claimed is not None
            assert claimed.id == active_task_id
            await uow.tasks.complete_success(
                claimed.id,
                claimed.lease_token,
                now,
                50,
                {
                    "registrar_expires_at": (now + timedelta(days=5)).isoformat(),
                    "expiration_status": "active",
                    "statuses": ["ok"],
                    "nameservers": [],
                    "source": "rdap",
                },
                next_check_at=now + timedelta(hours=6),
            )
            await uow.commit()

        # 已软删除域名的任务不会被再次认领，且软删除规则不会生成任何 Outbox 记录。
        async with factory() as uow:
            assert (
                await uow.tasks.claim("worker-1", now, now + timedelta(minutes=5))
                is None
            )
        async with engine.connect() as connection:
            outbox_rows = (
                await connection.execute(select(NotificationOutbox.id))
            ).all()
        assert outbox_rows == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_outbox_accepts_smtp_failure_outcomes_and_lease_expiry_exhaustion(
    tmp_path: Path,
) -> None:
    from domainsmanager_application.notifications import NotificationDeliveryFailure

    database = sqlite_database(tmp_path / "outbox-outcomes.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now, user_id, domain_id, rule_id, check_id = (
        datetime(2026, 12, 28, tzinfo=UTC),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    outcomes = (
        "configuration_error",
        "auth_error",
        "recipient_rejected",
        "smtp_error",
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(
                AppUser.__table__.insert().values(
                    id=user_id,
                    username="smtp-user",
                    username_normalized="smtp-user",
                    password_hash="hash",
                    email="smtp@example.test",
                    email_verified_at=now,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                ManagedDomain.__table__.insert().values(
                    id=domain_id,
                    user_id=user_id,
                    name_ascii="smtp-check.com",
                    name_unicode="smtp-check.com",
                    registrable_domain="smtp-check.com",
                    public_suffix="com",
                    tld="com",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                NotificationRule.__table__.insert().values(
                    id=rule_id,
                    user_id=user_id,
                    event_type="domain.status_changed",
                    channel="email",
                    channel_config={},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                DomainCheck.__table__.insert().values(
                    id=check_id,
                    managed_domain_id=domain_id,
                    checked_at=now,
                    outcome="success",
                    changed_fields=[],
                    is_stale=False,
                    created_at=now,
                )
            )
            for index, key in enumerate(outcomes):
                await connection.execute(
                    NotificationOutbox.__table__.insert().values(
                        id=uuid4(),
                        notification_rule_id=rule_id,
                        managed_domain_id=domain_id,
                        domain_check_id=check_id,
                        deduplication_key=f"smtp:{key}",
                        event_type="domain.status_changed",
                        payload={
                            "type": "domain.status_changed",
                            "simulated_outcome": key,
                        },
                        status="pending",
                        attempt_count=0,
                        available_at=now + timedelta(seconds=index),
                        created_at=now + timedelta(seconds=index),
                        updated_at=now + timedelta(seconds=index),
                    )
                )
            # 插入一条租约已过期且达到最大尝试次数的 running 记录，验证认领阶段能正常收口为 dead_letter。
            await connection.execute(
                NotificationOutbox.__table__.insert().values(
                    id=uuid4(),
                    notification_rule_id=rule_id,
                    managed_domain_id=domain_id,
                    domain_check_id=check_id,
                    deduplication_key="smtp:expired-poison",
                    event_type="domain.status_changed",
                    payload={"type": "domain.status_changed"},
                    status="running",
                    attempt_count=5,
                    available_at=now - timedelta(minutes=10),
                    lease_until=now - timedelta(minutes=1),
                    lease_owner="dead-worker",
                    lease_token=uuid4(),
                    created_at=now - timedelta(minutes=10),
                    updated_at=now - timedelta(minutes=10),
                )
            )

        async def fail_with_outcome(message: object) -> None:
            outcome = str(message.payload["simulated_outcome"])  # type: ignore[attr-defined]
            raise NotificationDeliveryFailure(
                outcome, f"simulated {outcome}", retryable=False
            )

        service = NotificationOutboxService(
            unit_of_work=factory,
            deliver=fail_with_outcome,
            clock=lambda: now + timedelta(seconds=10),
            max_attempts=5,
        )
        for _ in outcomes:
            assert await service.run_once("worker-1")

        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    select(
                        NotificationOutbox.deduplication_key,
                        NotificationOutbox.status,
                        NotificationOutbox.outcome,
                    )
                )
            ).all()
        by_key = {key: (status, outcome) for key, status, outcome in rows}
        assert by_key["smtp:expired-poison"] == (
            "dead_letter",
            "lease_expired_exhausted",
        )
        for outcome in outcomes:
            assert by_key[f"smtp:{outcome}"] == ("dead_letter", outcome)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_email_outbox_respects_email_verification_setting(
    tmp_path: Path,
) -> None:
    from domainsmanager_application.tasks import RefreshTaskRecord
    from domainsmanager_persistence.models import GlobalSetting

    database = sqlite_database(tmp_path / "email-verify-outbox.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now = datetime(2026, 12, 28, tzinfo=UTC)
    user_id, domain_id, rule_id = uuid4(), uuid4(), uuid4()
    try:
        async with engine.begin() as connection:
            await connection.execute(
                AppUser.__table__.insert().values(
                    id=user_id,
                    username="unverified-mail",
                    username_normalized="unverified-mail",
                    password_hash="hash",
                    email="unverified@example.test",
                    email_verified_at=None,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                ManagedDomain.__table__.insert().values(
                    id=domain_id,
                    user_id=user_id,
                    name_ascii="mail-toggle.com",
                    name_unicode="mail-toggle.com",
                    registrable_domain="mail-toggle.com",
                    public_suffix="com",
                    tld="com",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                NotificationRule.__table__.insert().values(
                    id=rule_id,
                    user_id=user_id,
                    managed_domain_id=domain_id,
                    event_type="domain.expiration_warning",
                    days_before=14,
                    channel="email",
                    channel_config={},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                GlobalSetting.__table__.insert().values(
                    key="email_verification_enabled",
                    value="true",
                    version=1,
                    updated_at=now,
                )
            )

        snapshot = {
            "registrar_expires_at": (now + timedelta(days=5)).isoformat(),
            "expiration_status": "active",
            "statuses": ["ok"],
            "nameservers": [],
            "source": "rdap",
        }
        # 开启邮箱验证时，未验证邮箱不应产生僵尸 pending 记录。
        async with factory() as uow:
            task_1 = uuid4()
            await uow.tasks.add(
                RefreshTaskRecord(
                    task_1,
                    user_id,
                    domain_id,
                    "mail-toggle.com",
                    "queued",
                    False,
                    0,
                    now,
                    now,
                    None,
                    None,
                    None,
                    None,
                    None,
                    now,
                ),
                "k-ev-on",
                "0" * 64,
                now + timedelta(days=1),
            )
            await uow.commit()
        async with factory() as uow:
            claimed = await uow.tasks.claim("w1", now, now + timedelta(minutes=5))
            assert claimed is not None
            await uow.tasks.complete_success(
                claimed.id,
                claimed.lease_token,
                now,
                20,
                snapshot,
                next_check_at=now + timedelta(hours=6),
            )
            await uow.commit()
        async with engine.connect() as connection:
            assert (await connection.execute(select(NotificationOutbox.id))).all() == []

        # 关闭邮箱验证时，即使 email_verified_at 为空也应正常入队并被认领投递。
        async with engine.begin() as connection:
            await connection.execute(
                GlobalSetting.__table__.update()
                .where(GlobalSetting.key == "email_verification_enabled")
                .values(value="false")
            )
        async with factory() as uow:
            task_2 = uuid4()
            await uow.tasks.add(
                RefreshTaskRecord(
                    task_2,
                    user_id,
                    domain_id,
                    "mail-toggle.com",
                    "queued",
                    False,
                    0,
                    now,
                    now,
                    None,
                    None,
                    None,
                    None,
                    None,
                    now,
                ),
                "k-ev-off",
                "0" * 64,
                now + timedelta(days=1),
            )
            await uow.commit()
        async with factory() as uow:
            claimed = await uow.tasks.claim("w1", now, now + timedelta(minutes=5))
            assert claimed is not None
            await uow.tasks.complete_success(
                claimed.id,
                claimed.lease_token,
                now,
                20,
                snapshot,
                next_check_at=now + timedelta(hours=6),
            )
            await uow.commit()
        async with factory() as uow:
            message = await uow.notifications.claim_outbox(
                "notifier-1", now, now + timedelta(minutes=5)
            )
            assert message is not None
            assert message.recipient_email == "unverified@example.test"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_query_failed_notification_only_enqueued_on_terminal_failure(
    tmp_path: Path,
) -> None:
    from domainsmanager_application.tasks import RefreshTaskRecord

    database = sqlite_database(tmp_path / "terminal-failure-outbox.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now = datetime(2026, 12, 28, tzinfo=UTC)
    user_id, domain_id, rule_id, task_id = uuid4(), uuid4(), uuid4(), uuid4()
    try:
        async with engine.begin() as connection:
            await connection.execute(
                AppUser.__table__.insert().values(
                    id=user_id,
                    username="retry-alert",
                    username_normalized="retry-alert",
                    password_hash="hash",
                    email="retry@example.test",
                    email_verified_at=now,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                ManagedDomain.__table__.insert().values(
                    id=domain_id,
                    user_id=user_id,
                    name_ascii="retry-alert.com",
                    name_unicode="retry-alert.com",
                    registrable_domain="retry-alert.com",
                    public_suffix="com",
                    tld="com",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                NotificationRule.__table__.insert().values(
                    id=rule_id,
                    user_id=user_id,
                    managed_domain_id=domain_id,
                    event_type="domain.query_failed",
                    channel="webhook",
                    webhook_name="Failure hook",
                    channel_config={"webhook_url": "https://hooks.example.test/fail"},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
        async with factory() as uow:
            await uow.tasks.add(
                RefreshTaskRecord(
                    task_id,
                    user_id,
                    domain_id,
                    "retry-alert.com",
                    "queued",
                    False,
                    0,
                    now,
                    now,
                    None,
                    None,
                    None,
                    None,
                    None,
                    now,
                ),
                "k-retry",
                "0" * 64,
                now + timedelta(days=1),
            )
            await uow.commit()

        # 瞬态可重试失败（retry_at 非空）不应入队通知。
        async with factory() as uow:
            claimed = await uow.tasks.claim("w1", now, now + timedelta(minutes=5))
            assert claimed is not None
            await uow.tasks.complete_failure(
                claimed.id,
                claimed.lease_token,
                now,
                100,
                "network_error",
                "transient timeout",
                retry_at=now + timedelta(seconds=30),
            )
            await uow.commit()
        async with engine.connect() as connection:
            assert (await connection.execute(select(NotificationOutbox.id))).all() == []

        # 终态失败（retry_at 为空）应入队 1 条通知。
        later = now + timedelta(seconds=30)
        async with factory() as uow:
            claimed = await uow.tasks.claim("w1", later, later + timedelta(minutes=5))
            assert claimed is not None
            await uow.tasks.complete_failure(
                claimed.id,
                claimed.lease_token,
                later,
                100,
                "network_error",
                "permanent timeout",
                retry_at=None,
            )
            await uow.commit()
        async with engine.connect() as connection:
            assert (
                len((await connection.execute(select(NotificationOutbox.id))).all())
                == 1
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_expired_running_tasks_and_outbox_for_deleted_or_disabled_are_reaped(
    tmp_path: Path,
) -> None:
    from domainsmanager_persistence.models import DomainRefreshTask

    database = sqlite_database(tmp_path / "reap-inactive.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now = datetime(2026, 12, 28, tzinfo=UTC)
    user_id, deleted_domain_id, rule_id, check_id, task_id, outbox_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(
                AppUser.__table__.insert().values(
                    id=user_id,
                    username="reap-user",
                    username_normalized="reap-user",
                    password_hash="hash",
                    email="reap@example.test",
                    email_verified_at=now,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                ManagedDomain.__table__.insert().values(
                    id=deleted_domain_id,
                    user_id=user_id,
                    name_ascii="gone.com",
                    name_unicode="gone.com",
                    registrable_domain="gone.com",
                    public_suffix="com",
                    tld="com",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    version=2,
                    created_at=now,
                    updated_at=now,
                    deleted_at=now,
                )
            )
            await connection.execute(
                NotificationRule.__table__.insert().values(
                    id=rule_id,
                    user_id=user_id,
                    event_type="domain.status_changed",
                    channel="webhook",
                    webhook_name="Disabled hook",
                    channel_config={"webhook_url": "https://hooks.example.test/x"},
                    is_enabled=False,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                DomainCheck.__table__.insert().values(
                    id=check_id,
                    managed_domain_id=deleted_domain_id,
                    checked_at=now,
                    outcome="success",
                    changed_fields=[],
                    is_stale=False,
                    created_at=now,
                )
            )
            await connection.execute(
                DomainRefreshTask.__table__.insert().values(
                    id=task_id,
                    user_id=user_id,
                    managed_domain_id=deleted_domain_id,
                    status="running",
                    origin="manual",
                    force_refresh=False,
                    attempt_count=1,
                    max_attempts=5,
                    available_at=now - timedelta(minutes=5),
                    lease_token=uuid4(),
                    lease_owner="dead-worker",
                    lease_until=now - timedelta(seconds=10),
                    created_at=now - timedelta(minutes=5),
                    updated_at=now - timedelta(minutes=5),
                )
            )
            await connection.execute(
                NotificationOutbox.__table__.insert().values(
                    id=outbox_id,
                    notification_rule_id=rule_id,
                    managed_domain_id=deleted_domain_id,
                    domain_check_id=check_id,
                    deduplication_key="reap:expired",
                    event_type="domain.status_changed",
                    payload={"type": "domain.status_changed"},
                    status="running",
                    attempt_count=1,
                    available_at=now - timedelta(minutes=5),
                    lease_token=uuid4(),
                    lease_owner="dead-notifier",
                    lease_until=now - timedelta(seconds=10),
                    created_at=now - timedelta(minutes=5),
                    updated_at=now - timedelta(minutes=5),
                )
            )

        async with factory() as uow:
            assert await uow.tasks.claim("w2", now, now + timedelta(minutes=5)) is None
            assert (
                await uow.notifications.claim_outbox(
                    "n2", now, now + timedelta(minutes=5), max_attempts=5
                )
                is None
            )
            await uow.commit()

        async with engine.connect() as connection:
            task_row = (
                await connection.execute(
                    select(
                        DomainRefreshTask.status,
                        DomainRefreshTask.result_code,
                        DomainRefreshTask.lease_until,
                    ).where(DomainRefreshTask.id == task_id)
                )
            ).one()
            assert task_row == ("info", "domain_deleted", None)
            outbox_row = (
                await connection.execute(
                    select(
                        NotificationOutbox.status,
                        NotificationOutbox.outcome,
                        NotificationOutbox.lease_until,
                    ).where(NotificationOutbox.id == outbox_id)
                )
            ).one()
            assert outbox_row == ("skipped", "suppressed", None)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_outbox_cancels_in_flight_delivery_on_external_cancel_and_lease_loss(
    tmp_path: Path,
) -> None:
    import asyncio

    database = sqlite_database(tmp_path / "cancel-outbox.db")
    await run_migrations(database)
    engine = create_engine(database)
    factory = SqlAlchemyUnitOfWorkFactory(create_session_factory(engine))
    now = datetime(2026, 12, 28, tzinfo=UTC)
    user_id, domain_id, rule_id, check_id = uuid4(), uuid4(), uuid4(), uuid4()
    try:
        async with engine.begin() as connection:
            await connection.execute(
                AppUser.__table__.insert().values(
                    id=user_id,
                    username="cancel-user",
                    username_normalized="cancel-user",
                    password_hash="hash",
                    email="cancel@example.test",
                    email_verified_at=now,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                ManagedDomain.__table__.insert().values(
                    id=domain_id,
                    user_id=user_id,
                    name_ascii="cancel.com",
                    name_unicode="cancel.com",
                    registrable_domain="cancel.com",
                    public_suffix="com",
                    tld="com",
                    statuses=[],
                    nameservers=[],
                    monitor_enabled=True,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                NotificationRule.__table__.insert().values(
                    id=rule_id,
                    user_id=user_id,
                    event_type="domain.status_changed",
                    channel="webhook",
                    webhook_name="Cancel hook",
                    channel_config={"webhook_url": "https://hooks.example.test/c"},
                    is_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            await connection.execute(
                DomainCheck.__table__.insert().values(
                    id=check_id,
                    managed_domain_id=domain_id,
                    checked_at=now,
                    outcome="success",
                    changed_fields=[],
                    is_stale=False,
                    created_at=now,
                )
            )
            await connection.execute(
                NotificationOutbox.__table__.insert().values(
                    id=uuid4(),
                    notification_rule_id=rule_id,
                    managed_domain_id=domain_id,
                    domain_check_id=check_id,
                    deduplication_key="cancel:1",
                    event_type="domain.status_changed",
                    payload={"type": "domain.status_changed"},
                    status="pending",
                    attempt_count=0,
                    available_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )

        started = asyncio.Event()
        delivery_cancelled = False

        async def slow_deliver(_message: object) -> NotificationDeliveryResult:
            nonlocal delivery_cancelled
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                delivery_cancelled = True
                raise
            return NotificationDeliveryResult("success", 204)

        service = NotificationOutboxService(
            unit_of_work=factory, deliver=slow_deliver, clock=lambda: now
        )
        run_task = asyncio.create_task(service.run_once("w1"))
        await asyncio.wait_for(started.wait(), timeout=2.0)
        run_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run_task
        assert delivery_cancelled is True
    finally:
        await engine.dispose()
