from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_application.notifications import (
    NotificationDeliveryRecord,
    NotificationRuleRecord,
    OutboxMessage,
)
from domainsmanager_persistence.models import (
    AppUser,
    NotificationOutbox,
    NotificationRule,
)


def as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class SqlAlchemyNotificationRuleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(
        self, user_id: UUID, domain_id: UUID | None
    ) -> list[NotificationRuleRecord]:
        statement = select(NotificationRule).where(
            NotificationRule.user_id == user_id, NotificationRule.deleted_at.is_(None)
        )
        if domain_id is not None:
            statement = statement.where(NotificationRule.managed_domain_id == domain_id)
        rows = (
            (
                await self._session.execute(
                    statement.order_by(NotificationRule.created_at)
                )
            )
            .scalars()
            .all()
        )
        return [self._record(row) for row in rows]

    async def get(self, user_id: UUID, rule_id: UUID) -> NotificationRuleRecord | None:
        row = (
            await self._session.execute(
                select(NotificationRule).where(
                    NotificationRule.id == rule_id,
                    NotificationRule.user_id == user_id,
                    NotificationRule.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        return self._record(row) if row is not None else None

    async def add(self, record: NotificationRuleRecord) -> None:
        self._session.add(
            NotificationRule(
                id=record.id,
                user_id=record.user_id,
                managed_domain_id=record.domain_id,
                event_type=record.event_type,
                days_before=record.days_before,
                channel=record.channel,
                webhook_name=record.webhook_name,
                channel_config=dict(record.channel_config),
                is_enabled=record.is_enabled,
                created_at=record.created_at,
                updated_at=record.updated_at,
                deleted_at=record.deleted_at,
            )
        )
        await self._session.flush()

    async def update(self, record: NotificationRuleRecord) -> None:
        row = (
            await self._session.execute(
                select(NotificationRule)
                .where(
                    NotificationRule.id == record.id,
                    NotificationRule.user_id == record.user_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if row is None:
            return
        row.managed_domain_id, row.event_type, row.days_before = (
            record.domain_id,
            record.event_type,
            record.days_before,
        )
        row.channel, row.webhook_name, row.channel_config, row.is_enabled = (
            record.channel,
            record.webhook_name,
            dict(record.channel_config),
            record.is_enabled,
        )
        row.updated_at, row.deleted_at = record.updated_at, record.deleted_at
        await self._session.flush()

    async def list_deliveries(
        self, user_id: UUID, limit: int
    ) -> list[NotificationDeliveryRecord]:
        rows = (
            await self._session.execute(
                select(NotificationOutbox, NotificationRule.channel)
                .join(
                    NotificationRule,
                    NotificationRule.id == NotificationOutbox.notification_rule_id,
                )
                .where(NotificationRule.user_id == user_id)
                .order_by(NotificationOutbox.created_at.desc())
                .limit(limit)
            )
        ).all()
        return [
            NotificationDeliveryRecord(
                id=outbox.id,
                domain_id=outbox.managed_domain_id,
                event_type=outbox.event_type,
                channel=channel,
                status=outbox.status,
                attempt_count=outbox.attempt_count,
                available_at=(
                    as_utc(outbox.available_at) if outbox.available_at else None
                ),
                sent_at=as_utc(outbox.sent_at) if outbox.sent_at else None,
                failure_reason=outbox.last_error,
                outcome=outbox.outcome,
                response_status_code=outbox.response_status_code,
                created_at=as_utc(outbox.created_at),
                updated_at=as_utc(outbox.updated_at),
            )
            for outbox, channel in rows
        ]

    async def claim_outbox(
        self, worker_id: str, now: datetime, lease_until: datetime
    ) -> OutboxMessage | None:
        claimable = or_(
            and_(
                NotificationOutbox.status == "pending",
                NotificationOutbox.available_at <= now,
            ),
            and_(
                NotificationOutbox.status == "running",
                NotificationOutbox.lease_until.is_not(None),
                NotificationOutbox.lease_until <= now,
            ),
        )
        row = (
            await self._session.execute(
                select(NotificationOutbox, NotificationRule, AppUser.email)
                .select_from(NotificationOutbox)
                .join(
                    NotificationRule,
                    NotificationRule.id == NotificationOutbox.notification_rule_id,
                )
                .join(AppUser, AppUser.id == NotificationRule.user_id)
                .where(
                    NotificationRule.is_enabled.is_(True),
                    NotificationRule.deleted_at.is_(None),
                    or_(
                        NotificationRule.channel != "email",
                        and_(
                            AppUser.email.is_not(None),
                            AppUser.email_verified_at.is_not(None),
                        ),
                    ),
                    claimable,
                )
                .order_by(NotificationOutbox.available_at, NotificationOutbox.id)
                .limit(1)
                # 仅锁定 notification_outbox 行，避免 PostgreSQL 锁住联表的 app_user 与 notification_rule。
                .with_for_update(skip_locked=True, of=NotificationOutbox)
            )
        ).one_or_none()
        if row is None:
            return None
        candidate, rule, email = row
        token = uuid4()
        # SQLite 忽略 FOR UPDATE，使用条件 UPDATE 围栏保证多 Worker 下仅有一个成功认领。
        claimed = (
            await self._session.execute(
                update(NotificationOutbox)
                .where(NotificationOutbox.id == candidate.id, claimable)
                .values(
                    status="running",
                    lease_token=token,
                    lease_owner=worker_id,
                    lease_until=lease_until,
                    attempt_count=NotificationOutbox.attempt_count + 1,
                    updated_at=now,
                )
                .returning(NotificationOutbox.attempt_count)
                .execution_options(synchronize_session=False)
            )
        ).one_or_none()
        if claimed is None:
            return None
        await self._session.flush()
        return OutboxMessage(
            candidate.id,
            token,
            rule.channel,
            dict(rule.channel_config),
            dict(candidate.payload),
            int(claimed[0]),
            email,
        )

    async def heartbeat_outbox(
        self, message_id: UUID, token: UUID, lease_until: datetime, at: datetime
    ) -> bool:
        result = await self._session.execute(
            update(NotificationOutbox)
            .where(
                NotificationOutbox.id == message_id,
                NotificationOutbox.status == "running",
                NotificationOutbox.lease_token == token,
            )
            .values(lease_until=lease_until, updated_at=at)
        )
        return result.rowcount == 1

    async def complete_outbox(
        self,
        message_id: UUID,
        token: UUID,
        at: datetime,
        *,
        outcome: str,
        response_status_code: int | None,
    ) -> bool:
        row = await self._locked_outbox(message_id, token)
        if row is None:
            return False
        row.status, row.sent_at, row.outcome, row.response_status_code = (
            "sent",
            at,
            outcome,
            response_status_code,
        )
        (
            row.last_error,
            row.lease_token,
            row.lease_owner,
            row.lease_until,
            row.updated_at,
        ) = None, None, None, None, at
        await self._session.flush()
        return True

    async def fail_outbox(
        self,
        message_id: UUID,
        token: UUID,
        at: datetime,
        error: str,
        max_attempts: int,
        retry_delay: timedelta,
        *,
        outcome: str,
        response_status_code: int | None,
        retryable: bool,
    ) -> bool:
        row = await self._locked_outbox(message_id, token)
        if row is None:
            return False
        row.status = (
            "dead_letter"
            if not retryable or row.attempt_count >= max_attempts
            else "pending"
        )
        row.available_at = at if row.status == "dead_letter" else at + retry_delay
        row.last_error, row.outcome, row.response_status_code = (
            error[:512],
            outcome,
            response_status_code,
        )
        row.lease_token, row.lease_owner, row.lease_until, row.updated_at = (
            None,
            None,
            None,
            at,
        )
        await self._session.flush()
        return True

    async def suppress_outbox(
        self, message_id: UUID, token: UUID, at: datetime, reason: str
    ) -> bool:
        row = await self._locked_outbox(message_id, token)
        if row is None:
            return False
        row.status = "skipped"
        row.last_error = reason[:512]
        row.outcome = "suppressed"
        row.response_status_code = None
        row.lease_token = None
        row.lease_owner = None
        row.lease_until = None
        row.updated_at = at
        await self._session.flush()
        return True

    async def _locked_outbox(
        self, message_id: UUID, token: UUID
    ) -> NotificationOutbox | None:
        return (
            await self._session.execute(
                select(NotificationOutbox)
                .where(
                    NotificationOutbox.id == message_id,
                    NotificationOutbox.status == "running",
                    NotificationOutbox.lease_token == token,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()

    @staticmethod
    def _record(row: NotificationRule) -> NotificationRuleRecord:
        return NotificationRuleRecord(
            row.id,
            row.user_id,
            row.managed_domain_id,
            row.event_type,
            row.days_before,
            row.channel,
            row.webhook_name,
            dict(row.channel_config),
            row.is_enabled,
            as_utc(row.created_at),
            as_utc(row.updated_at),
            as_utc(row.deleted_at) if row.deleted_at else None,
        )
