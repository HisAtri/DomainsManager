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
