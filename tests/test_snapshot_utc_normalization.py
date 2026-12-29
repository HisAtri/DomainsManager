from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from domainsmanager_application.tasks import RefreshTaskRecord
from domainsmanager_lookup._internal.parsers.rdap import RdapParser
from domainsmanager_lookup._internal.parsers.whois import WhoisParser
from domainsmanager_lookup._internal.whois_profiles.builtin.cl import ClWhoisParser
from domainsmanager_lookup._internal.whois_profiles.builtin.jp import JpWhoisParser
from domainsmanager_lookup._internal.whois_profiles.builtin.tw import TwWhoisParser
from domainsmanager_lookup._internal.whois_profiles.key_value import WhoisFieldMap
from domainsmanager_persistence.auth import SqlAlchemyUnitOfWorkFactory
from domainsmanager_persistence.db import (
    create_engine,
    create_session_factory,
    run_migrations,
)
from domainsmanager_persistence.models import (
    AppUser,
    ManagedDomain,
    NotificationOutbox,
    NotificationRule,
)
from domainsmanager_persistence.tasks import SqlAlchemyTaskRepository, as_utc
from tests.database import sqlite_database


def test_snapshot_datetime_normalizes_offset_and_naive_values_to_utc() -> None:
    jst = timezone(timedelta(hours=9))
    from_offset_str = SqlAlchemyTaskRepository._snapshot_datetime(
        "2026-12-31T00:00:00+09:00"
    )
    assert from_offset_str == datetime(2026, 12, 30, 15, 0, tzinfo=UTC)
    assert from_offset_str.tzinfo is UTC

    from_offset_dt = SqlAlchemyTaskRepository._snapshot_datetime(
        datetime(2026, 12, 31, 0, 0, tzinfo=jst)
    )
    assert from_offset_dt == datetime(2026, 12, 30, 15, 0, tzinfo=UTC)
    assert from_offset_dt.tzinfo is UTC

    from_naive_str = SqlAlchemyTaskRepository._snapshot_datetime("2026-12-31T00:00:00")
    assert from_naive_str == datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
    assert from_naive_str.tzinfo is UTC

    from_naive_dt = SqlAlchemyTaskRepository._snapshot_datetime(
        datetime(2026, 12, 31, 0, 0)
    )
    assert from_naive_dt == datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
    assert from_naive_dt.tzinfo is UTC

    assert SqlAlchemyTaskRepository._snapshot_datetime(None) is None
    with pytest.raises(TypeError):
        SqlAlchemyTaskRepository._snapshot_datetime(1234567890)


def test_lookup_parsers_normalize_non_utc_offsets_to_utc() -> None:
    rdap_dt = RdapParser._parse_datetime("2026-12-31T01:30:00+08:00")
    assert rdap_dt == datetime(2026, 12, 30, 17, 30, tzinfo=UTC)
    assert rdap_dt.tzinfo is UTC

    whois_dt = WhoisParser._date("2026-12-31T01:30:00+08:00")
    assert whois_dt == datetime(2026, 12, 30, 17, 30, tzinfo=UTC)
    assert whois_dt.tzinfo is UTC

    fields = WhoisFieldMap()
    tw_dt = TwWhoisParser(key="tw", version="1", fields=fields).parse_date(
        "2026-12-31 00:00:00 (UTC+8)"
    )
    assert tw_dt == datetime(2026, 12, 30, 16, 0, tzinfo=UTC)
    assert tw_dt.tzinfo is UTC

    jp_dt = JpWhoisParser(key="jp", version="1", fields=fields).parse_date(
        "2026/12/31 00:00:00 (JST)"
    )
    assert jp_dt == datetime(2026, 12, 30, 15, 0, tzinfo=UTC)
    assert jp_dt.tzinfo is UTC

    cl_dt = ClWhoisParser(key="cl", version="1", fields=fields).parse_date(
        "2026-12-30 22:00:00 CLST"
    )
    assert cl_dt == datetime(2026, 12, 31, 1, 0, tzinfo=UTC)
    assert cl_dt.tzinfo is UTC


@pytest.mark.asyncio
@pytest.mark.integration
async def test_complete_success_persists_utc_without_sqlite_drift_and_handles_naive_snapshot(
    tmp_path: Path,
) -> None:
    database = sqlite_database(tmp_path / "snapshot-utc.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    factory = SqlAlchemyUnitOfWorkFactory(sessions)
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    user_id, rule_id = uuid4(), uuid4()
    offset_domain_id, naive_domain_id = uuid4(), uuid4()
    offset_task_id, naive_task_id = uuid4(), uuid4()
    try:
        async with sessions.begin() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="utc-user",
                    username_normalized="utc-user",
                    password_hash="hash",
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.flush()
            session.add_all(
                [
                    ManagedDomain(
                        id=offset_domain_id,
                        user_id=user_id,
                        name_ascii="offset-test.jp",
                        name_unicode="offset-test.jp",
                        registrable_domain="offset-test.jp",
                        public_suffix="jp",
                        tld="jp",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=True,
                        version=1,
                        created_at=now,
                        updated_at=now,
                    ),
                    ManagedDomain(
                        id=naive_domain_id,
                        user_id=user_id,
                        name_ascii="naive-test.com",
                        name_unicode="naive-test.com",
                        registrable_domain="naive-test.com",
                        public_suffix="com",
                        tld="com",
                        statuses=[],
                        nameservers=[],
                        monitor_enabled=True,
                        version=1,
                        created_at=now,
                        updated_at=now,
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
                    created_at=now,
                    updated_at=now,
                )
            )

        async with factory() as uow:
            await uow.tasks.add(
                RefreshTaskRecord(
                    offset_task_id,
                    user_id,
                    offset_domain_id,
                    "offset-test.jp",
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
                "k-offset",
                "0" * 64,
                now + timedelta(days=1),
            )
            await uow.tasks.add(
                RefreshTaskRecord(
                    naive_task_id,
                    user_id,
                    naive_domain_id,
                    "naive-test.com",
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
                "k-naive",
                "0" * 64,
                now + timedelta(days=1),
            )
            await uow.commit()

        # 1. 非 UTC 偏移快照（+09:00 跨日到 UTC 前一天）应准确折算为 UTC 落盘，且去重键日期与调度器一致。
        async with factory() as uow:
            claimed = await uow.tasks.claim("w1", now, now + timedelta(minutes=5))
            assert claimed is not None
            await uow.tasks.complete_success(
                claimed.id,
                claimed.lease_token,
                now,
                25,
                {
                    "domain": "offset-test.jp",
                    "source": "whois",
                    "expiration_status": "active",
                    "expires_at": "2026-12-31T00:00:00+09:00",
                    "registrar_expires_at": "2026-12-31T00:00:00+09:00",
                    "registry_expires_at": "2026-12-31T00:00:00+09:00",
                },
                next_check_at=now + timedelta(days=7),
            )
            await uow.commit()

        # 2. naive 时间快照不应在到期预警比较时抛 TypeError，而是按 UTC 处理并正常入队。
        async with factory() as uow:
            claimed = await uow.tasks.claim("w1", now, now + timedelta(minutes=5))
            assert claimed is not None
            await uow.tasks.complete_success(
                claimed.id,
                claimed.lease_token,
                now,
                25,
                {
                    "domain": "naive-test.com",
                    "source": "rdap",
                    "expiration_status": "active",
                    "expires_at": "2026-12-28T00:00:00",
                    "registrar_expires_at": "2026-12-28T00:00:00",
                    "registry_expires_at": "2026-12-28T00:00:00",
                },
                next_check_at=now + timedelta(days=7),
            )
            await uow.commit()

        async with sessions.begin() as session:
            offset_domain = await session.get(ManagedDomain, offset_domain_id)
            assert offset_domain is not None
            assert as_utc(offset_domain.expires_at) == datetime(
                2026, 12, 30, 15, 0, tzinfo=UTC
            )
            assert as_utc(offset_domain.registrar_expires_at) == datetime(
                2026, 12, 30, 15, 0, tzinfo=UTC
            )

            naive_domain = await session.get(ManagedDomain, naive_domain_id)
            assert naive_domain is not None
            assert as_utc(naive_domain.registrar_expires_at) == datetime(
                2026, 12, 28, 0, 0, tzinfo=UTC
            )

            outbox_keys = set(
                (await session.execute(select(NotificationOutbox.deduplication_key)))
                .scalars()
                .all()
            )
            assert outbox_keys == {
                f"{rule_id}:{offset_domain_id}:2026-12-30:30",
                f"{rule_id}:{naive_domain_id}:2026-12-28:30",
            }
            # 调度器随后扫描不应因去重键日期不一致而重复入队。
            enqueued = await SqlAlchemyTaskRepository(
                session
            ).enqueue_due_expiration_warnings(now, limit=10)
            assert enqueued == 0
    finally:
        await engine.dispose()
