from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

from domainsmanager_application.auth import UnitOfWorkFactory

logger = logging.getLogger(__name__)
from domainsmanager_application.domains import DomainNotFoundError


class NotificationRuleError(RuntimeError):
    code = "notification_rule_error"


class NotificationRuleNotFoundError(NotificationRuleError):
    code = "not_found"


class NotificationDeliverySuppressed(RuntimeError):
    """A notification was intentionally not sent by the delivery policy."""


@dataclass(frozen=True, slots=True)
class NotificationDeliveryResult:
    outcome: str
    response_status_code: int | None = None


class NotificationDeliveryFailure(RuntimeError):
    def __init__(
        self,
        outcome: str,
        message: str,
        *,
        response_status_code: int | None = None,
        retryable: bool,
        retry_after: timedelta | None = None,
    ) -> None:
        super().__init__(message)
        self.outcome = outcome
        self.response_status_code = response_status_code
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class NotificationRuleRecord:
    id: UUID
    user_id: UUID
    domain_id: UUID | None
    event_type: str
    days_before: int | None
    channel: str
    webhook_name: str | None
    channel_config: dict
    is_enabled: bool
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    domain_name: str | None = None


class NotificationRuleRepository(Protocol):
    async def list(
        self, user_id: UUID, domain_id: UUID | None
    ) -> list[NotificationRuleRecord]: ...
    async def get(
        self, user_id: UUID, rule_id: UUID, *, for_update: bool = False
    ) -> NotificationRuleRecord | None: ...
    async def add(self, record: NotificationRuleRecord) -> None: ...
    async def update(self, record: NotificationRuleRecord) -> None: ...


@dataclass(frozen=True, slots=True)
class OutboxMessage:
    id: UUID
    lease_token: UUID
    channel: str
    channel_config: dict
    payload: dict
    attempt_count: int
    recipient_email: str | None


@dataclass(frozen=True, slots=True)
class NotificationDeliveryRecord:
    id: UUID
    domain_id: UUID
    event_type: str
    channel: str
    status: str
    attempt_count: int
    available_at: datetime | None
    sent_at: datetime | None
    failure_reason: str | None
    outcome: str | None
    response_status_code: int | None
    created_at: datetime
    updated_at: datetime
    domain_name: str | None = None


class NotificationOutboxRepository(Protocol):
    async def list_deliveries(
        self, user_id: UUID, limit: int
    ) -> list[NotificationDeliveryRecord]: ...

    async def heartbeat_outbox(
        self, message_id: UUID, token: UUID, lease_until: datetime, at: datetime
    ) -> bool: ...

    async def suppress_outbox(
        self, message_id: UUID, token: UUID, at: datetime, reason: str
    ) -> bool: ...


class NotificationOutboxService:
    def __init__(
        self,
        *,
        unit_of_work: UnitOfWorkFactory,
        deliver: Callable[[OutboxMessage], Awaitable[NotificationDeliveryResult]],
        clock: Callable[[], datetime] | None = None,
        lease_duration: timedelta = timedelta(minutes=2),
        max_attempts: int = 5,
        retry_base_delay: timedelta = timedelta(minutes=1),
        retry_max_delay: timedelta = timedelta(hours=1),
    ) -> None:
        self._unit_of_work, self._deliver, self._clock = (
            unit_of_work,
            deliver,
            clock or (lambda: datetime.now(UTC)),
        )
        self._lease_duration, self._max_attempts = lease_duration, max_attempts
        self._retry_base_delay, self._retry_max_delay = (
            retry_base_delay,
            retry_max_delay,
        )

    async def run_once(self, worker_id: str) -> bool:
        now = self._clock()
        async with self._unit_of_work() as uow:
            message = await uow.notifications.claim_outbox(
                worker_id,
                now,
                now + self._lease_duration,
                max_attempts=self._max_attempts,
            )
            # 始终提交以落盘 claim_outbox 对过期耗尽通知的 dead_letter 收口。
            await uow.commit()
        if message is None:
            return False
        stop_heartbeat = asyncio.Event()
        lease_lost = asyncio.Event()
        deliver_task = asyncio.create_task(
            self._deliver(message),
            name=f"outbox-deliver-{message.id}",
        )
        heartbeat = asyncio.create_task(
            self._maintain_lease(message, stop_heartbeat, lease_lost, deliver_task),
            name=f"outbox-lease-{message.id}",
        )
        try:
            result = await deliver_task
        except asyncio.CancelledError:
            # 租约丢失触发的内部取消直接结束本轮；外部取消先取消并等待投递协程结束再上抛。
            if not lease_lost.is_set():
                if not deliver_task.done():
                    deliver_task.cancel()
                await asyncio.gather(deliver_task, return_exceptions=True)
                raise
            return True
        except NotificationDeliverySuppressed as error:
            async with self._unit_of_work() as uow:
                await uow.notifications.suppress_outbox(
                    message.id, message.lease_token, self._clock(), str(error)
                )
                await uow.commit()
        except NotificationDeliveryFailure as error:
            async with self._unit_of_work() as uow:
                retry_delay = (
                    max(timedelta(0), error.retry_after)
                    if error.retry_after is not None
                    else self._retry_delay(message.attempt_count)
                )
                await uow.notifications.fail_outbox(
                    message.id,
                    message.lease_token,
                    self._clock(),
                    str(error),
                    self._max_attempts,
                    min(retry_delay, self._retry_max_delay),
                    outcome=error.outcome,
                    response_status_code=error.response_status_code,
                    retryable=error.retryable,
                )
                await uow.commit()
        except Exception:  # noqa: BLE001 - enforce a fully sanitized fallback
            async with self._unit_of_work() as uow:
                await uow.notifications.fail_outbox(
                    message.id,
                    message.lease_token,
                    self._clock(),
                    "Notification delivery failed",
                    self._max_attempts,
                    self._retry_delay(message.attempt_count),
                    outcome="network_error",
                    response_status_code=None,
                    retryable=True,
                )
                await uow.commit()
        else:
            async with self._unit_of_work() as uow:
                await uow.notifications.complete_outbox(
                    message.id,
                    message.lease_token,
                    self._clock(),
                    outcome=result.outcome,
                    response_status_code=result.response_status_code,
                )
                await uow.commit()
        finally:
            stop_heartbeat.set()
            try:
                await heartbeat
            except Exception:
                logger.warning(
                    "Outbox lease heartbeat failed for %s", message.id, exc_info=True
                )
        return True

    async def _maintain_lease(
        self,
        message: OutboxMessage,
        stop: asyncio.Event,
        lease_lost: asyncio.Event,
        deliver_task: asyncio.Task[NotificationDeliveryResult],
    ) -> None:
        """投递 SMTP/Webhook 期间定期续约租约；续租失败时立即中断在途投递，降低重复发送窗口。"""
        interval = max(1.0, self._lease_duration.total_seconds() / 3)
        while True:
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                return
            except TimeoutError:
                now = self._clock()
                try:
                    async with self._unit_of_work() as uow:
                        renewed = await uow.notifications.heartbeat_outbox(
                            message.id,
                            message.lease_token,
                            now + self._lease_duration,
                            now,
                        )
                        if not renewed:
                            lease_lost.set()
                            if not deliver_task.done():
                                deliver_task.cancel()
                            return
                        await uow.commit()
                except Exception:
                    logger.warning(
                        "Transient outbox heartbeat error for %s",
                        message.id,
                        exc_info=True,
                    )

    def _retry_delay(self, attempt_count: int) -> timedelta:
        return min(
            self._retry_base_delay * (2 ** max(attempt_count - 1, 0)),
            self._retry_max_delay,
        )


class NotificationRuleService:
    def __init__(self, *, unit_of_work: UnitOfWorkFactory) -> None:
        self._unit_of_work = unit_of_work

    async def list(
        self, user_id: UUID, domain_id: UUID | None = None
    ) -> list[NotificationRuleRecord]:
        async with self._unit_of_work() as uow:
            if (
                domain_id is not None
                and await uow.domains.get(user_id, domain_id) is None
            ):
                raise DomainNotFoundError("domain was not found")
            return await uow.notifications.list(user_id, domain_id)

    async def create(
        self,
        user_id: UUID,
        *,
        domain_id: UUID | None,
        event_type: str,
        days_before: int | None,
        channel: str,
        webhook_name: str | None,
        channel_config: dict,
    ) -> NotificationRuleRecord:
        now = datetime.now(UTC)
        async with self._unit_of_work() as uow:
            domain_name: str | None = None
            if domain_id is not None:
                domain = await uow.domains.get(user_id, domain_id)
                if domain is None:
                    raise DomainNotFoundError("domain was not found")
                domain_name = domain.name_unicode
            record = NotificationRuleRecord(
                uuid4(),
                user_id,
                domain_id,
                event_type,
                days_before,
                channel,
                webhook_name,
                channel_config,
                True,
                now,
                now,
                domain_name=domain_name,
            )
            await uow.notifications.add(record)
            await uow.commit()
        return record

    async def get(self, user_id: UUID, rule_id: UUID) -> NotificationRuleRecord:
        async with self._unit_of_work() as uow:
            rule = await uow.notifications.get(user_id, rule_id)
        if rule is None:
            raise NotificationRuleNotFoundError("notification rule was not found")
        return rule

    async def update(
        self,
        user_id: UUID,
        rule_id: UUID,
        *,
        domain_id: UUID | None,
        event_type: str,
        days_before: int | None,
        channel: str,
        webhook_name: str | None,
        channel_config: dict,
        is_enabled: bool,
    ) -> NotificationRuleRecord:
        now = datetime.now(UTC)
        async with self._unit_of_work() as uow:
            existing = await uow.notifications.get(user_id, rule_id)
            if existing is None:
                raise NotificationRuleNotFoundError("notification rule was not found")
            domain_name: str | None = None
            if domain_id is not None:
                domain = await uow.domains.get(user_id, domain_id)
                if domain is None:
                    raise DomainNotFoundError("domain was not found")
                domain_name = domain.name_unicode
            updated = NotificationRuleRecord(
                rule_id,
                user_id,
                domain_id,
                event_type,
                days_before,
                channel,
                webhook_name,
                channel_config,
                is_enabled,
                existing.created_at,
                now,
                domain_name=domain_name,
            )
            await uow.notifications.update(updated)
            await uow.commit()
        return updated

    async def patch(
        self,
        user_id: UUID,
        rule_id: UUID,
        values: dict,
        *,
        validator: Callable[[str, int | None, str, str | None, str | None], None],
    ) -> NotificationRuleRecord:
        """在单一加锁事务内完成读取、局部合并、校验与写入，消除并发 PATCH 的 TOCTOU 覆盖竞态。"""
        now = datetime.now(UTC)
        async with self._unit_of_work() as uow:
            existing = await uow.notifications.get(user_id, rule_id, for_update=True)
            if existing is None:
                raise NotificationRuleNotFoundError("notification rule was not found")
            event_type = values.get("event_type", existing.event_type)
            channel = values.get("channel", existing.channel)
            days_before = values.get("days_before", existing.days_before)
            webhook_url = values.get(
                "webhook_url", existing.channel_config.get("webhook_url")
            )
            webhook_name = values.get("webhook_name", existing.webhook_name)
            domain_id = values.get("domain_id", existing.domain_id)
            is_enabled = values.get("enabled", existing.is_enabled)
            validator(
                event_type,
                days_before,
                channel,
                str(webhook_url) if webhook_url else None,
                webhook_name,
            )
            domain_name: str | None = None
            if domain_id is not None:
                domain = await uow.domains.get(user_id, domain_id)
                if domain is None:
                    raise DomainNotFoundError("domain was not found")
                domain_name = domain.name_unicode
            updated = NotificationRuleRecord(
                rule_id,
                user_id,
                domain_id,
                event_type,
                days_before,
                channel,
                webhook_name.strip() if webhook_name else None,
                {"webhook_url": str(webhook_url)} if webhook_url else {},
                is_enabled,
                existing.created_at,
                now,
                domain_name=domain_name,
            )
            await uow.notifications.update(updated)
            await uow.commit()
        return updated

    async def delete(self, user_id: UUID, rule_id: UUID) -> None:
        # 在同一事务内读取并软删除，避免并发修改造成竞态并保证 updated_at 与 deleted_at 一致。
        now = datetime.now(UTC)
        async with self._unit_of_work() as uow:
            existing = await uow.notifications.get(user_id, rule_id)
            if existing is None:
                raise NotificationRuleNotFoundError("notification rule was not found")
            deleted = NotificationRuleRecord(
                existing.id,
                existing.user_id,
                existing.domain_id,
                existing.event_type,
                existing.days_before,
                existing.channel,
                existing.webhook_name,
                existing.channel_config,
                False,
                existing.created_at,
                now,
                now,
            )
            await uow.notifications.update(deleted)
            await uow.commit()

    async def list_deliveries(
        self, user_id: UUID, *, limit: int = 50
    ) -> list[NotificationDeliveryRecord]:
        async with self._unit_of_work() as uow:
            return await uow.notifications.list_deliveries(user_id, limit)
