from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_application.notifications import (
    NotificationDeliveryRecord,
    NotificationRuleRecord,
    OutboxMessage,
)
from domainsmanager_persistence.models import (
    AppUser,
    GlobalSetting,
    ManagedDomain,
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
        # 直接左连接未软删除域名返回展示名称，避免前端为了反查域名而全量拉取域名列表。
        statement = (
            select(NotificationRule, ManagedDomain.name_unicode)
            .outerjoin(
                ManagedDomain,
                and_(
                    ManagedDomain.id == NotificationRule.managed_domain_id,
                    ManagedDomain.deleted_at.is_(None),
                ),
            )
            .where(
                NotificationRule.user_id == user_id,
                NotificationRule.deleted_at.is_(None),
            )
        )
        if domain_id is not None:
            statement = statement.where(NotificationRule.managed_domain_id == domain_id)
        rows = (
            await self._session.execute(statement.order_by(NotificationRule.created_at))
        ).all()
        return [self._record(row, domain_name) for row, domain_name in rows]

    async def get(
        self, user_id: UUID, rule_id: UUID, *, for_update: bool = False
    ) -> NotificationRuleRecord | None:
        if for_update:
            # PostgreSQL 禁止对 OUTER JOIN 的可空侧使用 FOR UPDATE，加锁读只锁定规则表。
            statement = (
                select(NotificationRule)
                .where(
                    NotificationRule.id == rule_id,
                    NotificationRule.user_id == user_id,
                    NotificationRule.deleted_at.is_(None),
                )
                .with_for_update()
            )
            row = (await self._session.execute(statement)).scalar_one_or_none()
            return self._record(row) if row is not None else None
        statement = (
            select(NotificationRule, ManagedDomain.name_unicode)
            .outerjoin(
                ManagedDomain,
                and_(
                    ManagedDomain.id == NotificationRule.managed_domain_id,
                    ManagedDomain.deleted_at.is_(None),
                ),
            )
            .where(
                NotificationRule.id == rule_id,
                NotificationRule.user_id == user_id,
                NotificationRule.deleted_at.is_(None),
            )
        )
        result = (await self._session.execute(statement)).one_or_none()
        return self._record(result[0], result[1]) if result is not None else None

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
        # 规则被禁用或软删除时，同步将关联的待发送通知置为 skipped，防止遗留僵尸 pending 记录。
        if not record.is_enabled or record.deleted_at is not None:
            await self._session.execute(
                update(NotificationOutbox)
                .where(
                    NotificationOutbox.notification_rule_id == record.id,
                    NotificationOutbox.status == "pending",
                )
                .values(
                    status="skipped",
                    outcome="suppressed",
                    last_error="Notification rule was disabled or deleted",
                    updated_at=record.updated_at,
                )
            )
        await self._session.flush()

    async def list_deliveries(
        self, user_id: UUID, limit: int
    ) -> list[NotificationDeliveryRecord]:
        rows = (
            await self._session.execute(
                select(
                    NotificationOutbox,
                    NotificationRule.channel,
                    ManagedDomain.name_unicode,
                )
                .join(
                    NotificationRule,
                    NotificationRule.id == NotificationOutbox.notification_rule_id,
                )
                .outerjoin(
                    ManagedDomain,
                    and_(
                        ManagedDomain.id == NotificationOutbox.managed_domain_id,
                        ManagedDomain.deleted_at.is_(None),
                    ),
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
                domain_name=domain_name,
            )
            for outbox, channel, domain_name in rows
        ]

    async def claim_outbox(
        self,
        worker_id: str,
        now: datetime,
        lease_until: datetime,
        *,
        max_attempts: int | None = None,
    ) -> OutboxMessage | None:
        verification_value = await self._session.scalar(
            select(GlobalSetting.value).where(
                GlobalSetting.key == "email_verification_enabled"
            )
        )
        email_verification_enabled = (
            verification_value is not None
            and verification_value.strip().lower() == "true"
        )
        email_eligible = (
            and_(
                AppUser.email.is_not(None),
                AppUser.email_verified_at.is_not(None),
            )
            if email_verification_enabled
            else AppUser.email.is_not(None)
        )
        email_ineligible = (
            or_(
                AppUser.email.is_(None),
                AppUser.email_verified_at.is_(None),
            )
            if email_verification_enabled
            else AppUser.email.is_(None)
        )
        # 域名已软删除或通知规则已停用/软删除且租约过期时，直接收口为 skipped，
        # 避免因 claim_outbox() 过滤而永久滞留 running 并触发租约过期告警。
        deleted_domain_ids = select(ManagedDomain.id).where(
            ManagedDomain.deleted_at.is_not(None)
        )
        inactive_rule_ids = select(NotificationRule.id).where(
            or_(
                NotificationRule.is_enabled.is_(False),
                NotificationRule.deleted_at.is_not(None),
            )
        )
        await self._session.execute(
            update(NotificationOutbox)
            .where(
                NotificationOutbox.status == "running",
                NotificationOutbox.lease_until.is_not(None),
                NotificationOutbox.lease_until <= now,
                or_(
                    NotificationOutbox.managed_domain_id.in_(deleted_domain_ids),
                    NotificationOutbox.notification_rule_id.in_(inactive_rule_ids),
                ),
            )
            .values(
                status="skipped",
                outcome="suppressed",
                last_error="Domain deleted or rule disabled before delivery completed",
                lease_token=None,
                lease_owner=None,
                lease_until=None,
                updated_at=now,
            )
        )
        # 用户清空邮箱、管理员变更邮箱或全局开启邮箱验证后，已有待投递/租约过期的不可投递邮件通知
        # 会被下方认领查询过滤；在此统一收口为 skipped，避免沦为永久僵尸记录并持续触发租约过期告警，
        # 同时确保 cleanup.py 能够按终态策略正常清理通知及其关联的检查快照。
        ineligible_email_rule_ids = (
            select(NotificationRule.id)
            .join(AppUser, AppUser.id == NotificationRule.user_id)
            .where(
                NotificationRule.channel == "email",
                email_ineligible,
            )
        )
        await self._session.execute(
            update(NotificationOutbox)
            .where(
                NotificationOutbox.notification_rule_id.in_(ineligible_email_rule_ids),
                or_(
                    NotificationOutbox.status == "pending",
                    and_(
                        NotificationOutbox.status == "running",
                        NotificationOutbox.lease_until.is_not(None),
                        NotificationOutbox.lease_until <= now,
                    ),
                ),
            )
            .values(
                status="skipped",
                outcome="suppressed",
                last_error="Recipient email is missing or unverified",
                lease_token=None,
                lease_owner=None,
                lease_until=None,
                updated_at=now,
            )
        )
        if max_attempts is not None:
            # 租约过期且已耗尽最大重试次数的通知直接转入 dead_letter，避免毒丸消息无限重领。
            await self._session.execute(
                update(NotificationOutbox)
                .where(
                    NotificationOutbox.status == "running",
                    NotificationOutbox.lease_until.is_not(None),
                    NotificationOutbox.lease_until <= now,
                    NotificationOutbox.attempt_count >= max_attempts,
                )
                .values(
                    status="dead_letter",
                    outcome="lease_expired_exhausted",
                    last_error="Notification exceeded max attempts after worker lease expiry",
                    lease_token=None,
                    lease_owner=None,
                    lease_until=None,
                    updated_at=now,
                )
            )
        running_expired = and_(
            NotificationOutbox.status == "running",
            NotificationOutbox.lease_until.is_not(None),
            NotificationOutbox.lease_until <= now,
            *(
                (NotificationOutbox.attempt_count < max_attempts,)
                if max_attempts is not None
                else ()
            ),
        )
        claimable = or_(
            and_(
                NotificationOutbox.status == "pending",
                NotificationOutbox.available_at <= now,
            ),
            running_expired,
        )
        row = (
            await self._session.execute(
                select(NotificationOutbox, NotificationRule, AppUser.email)
                .select_from(NotificationOutbox)
                .join(
                    NotificationRule,
                    NotificationRule.id == NotificationOutbox.notification_rule_id,
                )
                .join(
                    ManagedDomain,
                    ManagedDomain.id == NotificationOutbox.managed_domain_id,
                )
                .join(AppUser, AppUser.id == NotificationRule.user_id)
                .where(
                    NotificationRule.is_enabled.is_(True),
                    NotificationRule.deleted_at.is_(None),
                    ManagedDomain.deleted_at.is_(None),
                    or_(
                        NotificationRule.channel != "email",
                        email_eligible,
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
        # 使用带 lease_token 的条件 UPDATE 围栏，避免 SQLite 忽略 FOR UPDATE 时旧 Worker 覆盖新租约。
        result = await self._session.execute(
            update(NotificationOutbox)
            .where(
                NotificationOutbox.id == message_id,
                NotificationOutbox.status == "running",
                NotificationOutbox.lease_token == token,
            )
            .values(
                status="sent",
                sent_at=at,
                outcome=outcome,
                response_status_code=response_status_code,
                last_error=None,
                lease_token=None,
                lease_owner=None,
                lease_until=None,
                updated_at=at,
            )
        )
        return result.rowcount == 1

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
        is_terminal = (
            NotificationOutbox.attempt_count >= max_attempts
            if retryable
            else NotificationOutbox.id.is_not(None)
        )
        next_status = case((is_terminal, "dead_letter"), else_="pending")
        next_available_at = case((is_terminal, at), else_=at + retry_delay)
        result = await self._session.execute(
            update(NotificationOutbox)
            .where(
                NotificationOutbox.id == message_id,
                NotificationOutbox.status == "running",
                NotificationOutbox.lease_token == token,
            )
            .values(
                status=next_status,
                available_at=next_available_at,
                last_error=error[:512],
                outcome=outcome,
                response_status_code=response_status_code,
                lease_token=None,
                lease_owner=None,
                lease_until=None,
                updated_at=at,
            )
        )
        return result.rowcount == 1

    async def suppress_outbox(
        self, message_id: UUID, token: UUID, at: datetime, reason: str
    ) -> bool:
        result = await self._session.execute(
            update(NotificationOutbox)
            .where(
                NotificationOutbox.id == message_id,
                NotificationOutbox.status == "running",
                NotificationOutbox.lease_token == token,
            )
            .values(
                status="skipped",
                last_error=reason[:512],
                outcome="suppressed",
                response_status_code=None,
                lease_token=None,
                lease_owner=None,
                lease_until=None,
                updated_at=at,
            )
        )
        return result.rowcount == 1

    @staticmethod
    def _record(
        row: NotificationRule, domain_name: str | None = None
    ) -> NotificationRuleRecord:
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
            domain_name,
        )
