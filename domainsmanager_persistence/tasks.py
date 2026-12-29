from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_application.tasks import (
    CheckPage,
    DomainCheckRawResponseRecord,
    DomainCheckRecord,
    IdempotencyConflictError,
    RefreshTaskRecord,
    TaskPage,
)
from domainsmanager_lookup.store import decode_stored_raw_response
from domainsmanager_persistence.models import (
    AppUser,
    DomainCheck,
    DomainRefreshTask,
    GlobalSetting,
    IdempotencyRecord,
    LookupRecord,
    ManagedDomain,
    NotificationOutbox,
    NotificationRule,
)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


class SqlAlchemyTaskRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_idempotent(
        self,
        user_id: UUID,
        operation: str,
        resource_id: UUID,
        key: str,
        *,
        now: datetime | None = None,
    ) -> IdempotencyRecord | None:
        effective_now = now or datetime.now(UTC)
        result = await self._session.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.user_id == user_id,
                IdempotencyRecord.operation == operation,
                IdempotencyRecord.resource_id == resource_id,
                IdempotencyRecord.key == key,
                # 严格过滤已过期的幂等记录，防止过期键长期返回旧任务或触发误报 409 冲突。
                IdempotencyRecord.expires_at > effective_now,
            )
        )
        return result.scalar_one_or_none()

    async def add(
        self,
        task: RefreshTaskRecord,
        key: str,
        fingerprint: str,
        expires_at: datetime,
    ) -> RefreshTaskRecord:
        await self._lock_domain(task.domain_id)
        replay = await self.get_idempotent(
            task.user_id,
            "domain_refresh",
            task.domain_id,
            key,
            now=task.created_at,
        )
        if replay is not None:
            if replay.request_fingerprint != fingerprint:
                raise IdempotencyConflictError(
                    "idempotency key has a different request"
                )
            existing_task = await self.get(task.user_id, replay.task_id)
            if existing_task is not None:
                return existing_task
        existing = await self._active_for_domain(task.domain_id, for_update=True)
        if existing is not None:
            self._merge_queued_request(existing, task)
            await self._add_idempotency(task, existing.id, key, fingerprint, expires_at)
            return self._task_record(existing, task.domain_name)

        row = DomainRefreshTask(
            id=task.id,
            user_id=task.user_id,
            managed_domain_id=task.domain_id,
            status=task.status,
            origin=task.origin,
            force_refresh=task.force_refresh,
            attempt_count=task.attempt_count,
            max_attempts=task.max_attempts,
            available_at=task.available_at or task.created_at,
            created_at=task.created_at,
            updated_at=task.updated_at,
            result_code=task.result_code,
            result_message=task.result_message,
            source_check_id=task.source_check_id,
            fresh_until=task.fresh_until,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(row)
                await self._session.flush()
        except IntegrityError:
            existing = await self._active_for_domain(task.domain_id, for_update=True)
            if existing is None:
                raise
            self._merge_queued_request(existing, task)
            await self._add_idempotency(task, existing.id, key, fingerprint, expires_at)
            return self._task_record(existing, task.domain_name)

        await self._add_idempotency(task, task.id, key, fingerprint, expires_at)
        return task

    async def _lock_domain(self, domain_id: UUID) -> None:
        # Always lock parent before task. SQLite's no-op write also starts a real
        # transaction before SAVEPOINT, avoiding a task committed without its key.
        if self._session.bind.dialect.name == "sqlite":
            await self._session.execute(
                update(ManagedDomain)
                .where(ManagedDomain.id == domain_id)
                .values(version=ManagedDomain.version)
                .execution_options(synchronize_session=False)
            )
        else:
            await self._session.execute(
                select(ManagedDomain.id)
                .where(ManagedDomain.id == domain_id)
                .with_for_update()
            )

    @staticmethod
    def _merge_queued_request(
        existing: DomainRefreshTask, incoming: RefreshTaskRecord
    ) -> None:
        # A running request has already chosen its lookup options. Queued work can
        # still honor a stronger request without introducing a second task.
        if existing.status == "queued":
            existing.force_refresh = existing.force_refresh or incoming.force_refresh
            if incoming.origin != "scheduled" and existing.origin == "scheduled":
                existing.origin = incoming.origin
                # Only expedite untouched scheduled work, never a retry cooldown.
                if existing.attempt_count == 0 and existing.error_code is None:
                    existing.available_at = min(
                        as_utc(existing.available_at),
                        incoming.available_at or incoming.created_at,
                    )
            existing.updated_at = incoming.updated_at

    async def _add_idempotency(
        self,
        task: RefreshTaskRecord,
        task_id: UUID,
        key: str,
        fingerprint: str,
        expires_at: datetime,
    ) -> None:
        existing = (
            await self._session.execute(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.user_id == task.user_id,
                    IdempotencyRecord.operation == "domain_refresh",
                    IdempotencyRecord.resource_id == task.domain_id,
                    IdempotencyRecord.key == key,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            if as_utc(existing.expires_at) > as_utc(task.created_at):
                if existing.request_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "idempotency key has a different request"
                    )
                return
            # 已过期的同名幂等键直接就地覆写，避免受唯一索引阻塞。
            existing.request_fingerprint = fingerprint
            existing.task_id = task_id
            existing.created_at = task.created_at
            existing.expires_at = expires_at
            await self._session.flush()
            return
        self._session.add(
            IdempotencyRecord(
                id=uuid4(),
                user_id=task.user_id,
                operation="domain_refresh",
                resource_id=task.domain_id,
                key=key,
                request_fingerprint=fingerprint,
                task_id=task_id,
                created_at=task.created_at,
                expires_at=expires_at,
            )
        )
        await self._session.flush()

    async def _active_for_domain(
        self, domain_id: UUID, *, for_update: bool = False
    ) -> DomainRefreshTask | None:
        statement = select(DomainRefreshTask).where(
            DomainRefreshTask.managed_domain_id == domain_id,
            DomainRefreshTask.status.in_(("queued", "running")),
        )
        if for_update:
            statement = statement.with_for_update()
        return (await self._session.execute(statement)).scalar_one_or_none()

    async def get(self, user_id: UUID, task_id: UUID) -> RefreshTaskRecord | None:
        result = await self._session.execute(
            select(DomainRefreshTask, ManagedDomain.name_ascii)
            .join(
                ManagedDomain, ManagedDomain.id == DomainRefreshTask.managed_domain_id
            )
            .where(
                DomainRefreshTask.id == task_id, DomainRefreshTask.user_id == user_id
            )
        )
        row = result.one_or_none()
        return self._task_record(*row) if row is not None else None

    async def get_any(self, task_id: UUID) -> RefreshTaskRecord | None:
        """供管理端按任务 ID 跨用户查询刷新任务状态。"""
        result = await self._session.execute(
            select(DomainRefreshTask, ManagedDomain.name_ascii)
            .join(
                ManagedDomain, ManagedDomain.id == DomainRefreshTask.managed_domain_id
            )
            .where(DomainRefreshTask.id == task_id)
        )
        row = result.one_or_none()
        return self._task_record(*row) if row is not None else None

    async def list(
        self, user_id: UUID, page: int, page_size: int, status: str | None
    ) -> TaskPage:
        filters = [DomainRefreshTask.user_id == user_id]
        if status is not None:
            filters.append(DomainRefreshTask.status == status)
        total = await self._session.scalar(
            select(func.count()).select_from(DomainRefreshTask).where(*filters)
        )
        rows = (
            await self._session.execute(
                select(DomainRefreshTask, ManagedDomain.name_ascii)
                .join(
                    ManagedDomain,
                    ManagedDomain.id == DomainRefreshTask.managed_domain_id,
                )
                .where(*filters)
                .order_by(
                    DomainRefreshTask.created_at.desc(), DomainRefreshTask.id.desc()
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
        return TaskPage(
            items=[self._task_record(*row) for row in rows],
            total=total or 0,
            page=page,
            page_size=page_size,
        )

    async def get_global_setting(self, key: str) -> str | None:
        row = await self._session.get(GlobalSetting, key)
        return row.value if row is not None else None

    async def set_global_setting(self, key: str, value: str, at: datetime) -> None:
        row = await self._session.get(GlobalSetting, key)
        if row is None:
            self._session.add(
                GlobalSetting(key=key, value=value, version=1, updated_at=at)
            )
        else:
            row.value = value
            # 同步递增 version，确保多进程通过版本摘要指纹能可靠感知配置变更。
            row.version += 1
            row.updated_at = at
        await self._session.flush()

    async def claim(
        self,
        worker_id: str,
        now: datetime,
        lease_until: datetime,
        *,
        next_check_at: datetime | None = None,
    ) -> RefreshTaskRecord | None:
        # 域名在任务运行期间被软删除且 Worker 崩溃导致租约过期时，直接收口为 domain_deleted，
        # 避免因 claim() 过滤 deleted_at 而永远滞留 running 并持续触发租约过期告警。
        deleted_domain_ids = select(ManagedDomain.id).where(
            ManagedDomain.deleted_at.is_not(None)
        )
        await self._session.execute(
            update(DomainRefreshTask)
            .where(
                DomainRefreshTask.status == "running",
                DomainRefreshTask.lease_until.is_not(None),
                DomainRefreshTask.lease_until <= now,
                DomainRefreshTask.managed_domain_id.in_(deleted_domain_ids),
            )
            .values(
                status="info",
                error_code=None,
                error_message=None,
                result_code="domain_deleted",
                result_message="Domain was deleted before refresh completed",
                completed_at=now,
                lease_token=None,
                lease_owner=None,
                lease_until=None,
                updated_at=now,
            )
        )
        # 租约过期且已耗尽 max_attempts 的任务直接收口为 failed，防止毒丸任务无限重领死循环。
        exhausted_domain_ids = (
            (
                await self._session.execute(
                    update(DomainRefreshTask)
                    .where(
                        DomainRefreshTask.status == "running",
                        DomainRefreshTask.lease_until.is_not(None),
                        DomainRefreshTask.lease_until <= now,
                        DomainRefreshTask.attempt_count
                        >= DomainRefreshTask.max_attempts,
                    )
                    .values(
                        status="failed",
                        error_code="lease_expired_exhausted",
                        error_message="Task exceeded max attempts after worker lease expiry",
                        result_code="failed",
                        result_message="Task exceeded max attempts after worker lease expiry",
                        completed_at=now,
                        lease_token=None,
                        lease_owner=None,
                        lease_until=None,
                        updated_at=now,
                    )
                    .returning(DomainRefreshTask.managed_domain_id)
                )
            )
            .scalars()
            .all()
        )
        # 若首次刷新在最后一次尝试时因 Worker 崩溃被收口，必须补齐开启监控域名的 next_check_at，
        # 否则该域名因 next_check_at 为空会被定时调度器永久遗忘。
        if exhausted_domain_ids and next_check_at is not None:
            await self._session.execute(
                update(ManagedDomain)
                .where(
                    ManagedDomain.id.in_(set(exhausted_domain_ids)),
                    ManagedDomain.monitor_enabled.is_(True),
                    ManagedDomain.deleted_at.is_(None),
                    ManagedDomain.next_check_at.is_(None),
                )
                .values(
                    next_check_at=next_check_at,
                    last_outcome="lease_expired_exhausted",
                    updated_at=now,
                    version=ManagedDomain.version + 1,
                )
            )
        claimable = or_(
            and_(
                DomainRefreshTask.status == "queued",
                DomainRefreshTask.available_at <= now,
            ),
            and_(
                DomainRefreshTask.status == "running",
                DomainRefreshTask.lease_until.is_not(None),
                DomainRefreshTask.lease_until <= now,
                DomainRefreshTask.attempt_count < DomainRefreshTask.max_attempts,
            ),
        )
        statement = (
            select(DomainRefreshTask, ManagedDomain.name_ascii)
            .join(
                ManagedDomain, ManagedDomain.id == DomainRefreshTask.managed_domain_id
            )
            # 过滤已软删除域名，避免 Worker 认领并继续对已删除域名发起外部查询。
            .where(claimable, ManagedDomain.deleted_at.is_(None))
            .order_by(DomainRefreshTask.created_at)
            .limit(1)
            .with_for_update(skip_locked=True, of=DomainRefreshTask)
        )
        row = (await self._session.execute(statement)).one_or_none()
        if row is None:
            return None
        candidate, domain_name = row
        token = uuid4()
        # SQLite ignores FOR UPDATE; a conditional write also fences competing
        # readers there, so only one worker can start the external lookup.
        task = (
            await self._session.execute(
                update(DomainRefreshTask)
                .where(DomainRefreshTask.id == candidate.id, claimable)
                .values(
                    status="running",
                    lease_token=token,
                    lease_owner=worker_id,
                    lease_until=lease_until,
                    started_at=func.coalesce(DomainRefreshTask.started_at, now),
                    updated_at=now,
                    attempt_count=DomainRefreshTask.attempt_count + 1,
                )
                .returning(DomainRefreshTask)
                .execution_options(populate_existing=True, synchronize_session="fetch")
            )
        ).scalar_one_or_none()
        if task is None:
            return None
        return self._task_record(task, domain_name)

    async def heartbeat(
        self, task_id: UUID, lease_token: UUID, lease_until: datetime, at: datetime
    ) -> bool:
        task = await self._locked_task(task_id, lease_token)
        if task is None:
            return False
        task.lease_until = lease_until
        task.updated_at = at
        await self._session.flush()
        return True

    async def complete_success(
        self,
        task_id: UUID,
        lease_token: UUID | None,
        at: datetime,
        duration_ms: int,
        snapshot: dict,
        *,
        next_check_at: datetime,
        lookup_record_id: UUID | None = None,
    ) -> DomainCheckRecord | None:
        task = await self._locked_task(task_id, lease_token)
        if task is None:
            return None
        previous_snapshot = await self._previous_success_snapshot(
            task.managed_domain_id
        )
        snapshot_hash = self._snapshot_hash(snapshot)
        check = DomainCheck(
            id=uuid4(),
            managed_domain_id=task.managed_domain_id,
            lookup_record_id=lookup_record_id,
            checked_at=at,
            duration_ms=duration_ms,
            outcome="success",
            protocol=snapshot.get("source"),
            source=snapshot.get("source_url"),
            snapshot=snapshot,
            snapshot_hash=snapshot_hash,
            changed_fields=self._changed_fields(previous_snapshot, snapshot),
            is_stale=False,
            created_at=at,
        )
        self._session.add(check)
        domain = await self._session.get(ManagedDomain, task.managed_domain_id)
        if domain is not None:
            domain.registrar_json = snapshot.get("registrar")
            domain.statuses = snapshot.get("statuses", [])
            domain.registered_at = self._snapshot_datetime(
                snapshot.get("registered_at")
            )
            domain.expires_at = self._snapshot_datetime(snapshot.get("expires_at"))
            domain.registry_expires_at = self._snapshot_datetime(
                snapshot.get("registry_expires_at")
            )
            domain.registrar_expires_at = self._snapshot_datetime(
                snapshot.get("registrar_expires_at")
            )
            domain.expiration_status = str(
                snapshot.get("expiration_status") or "unknown"
            )
            domain.expiration_checked_at = self._snapshot_datetime(
                snapshot.get("expiration_checked_at")
            )
            registrar_rdap_url = snapshot.get("registrar_rdap_url")
            domain.registrar_rdap_url = (
                registrar_rdap_url if isinstance(registrar_rdap_url, str) else None
            )
            domain.registry_updated_at = self._snapshot_datetime(
                snapshot.get("updated_at")
            )
            domain.nameservers = snapshot.get("nameservers", [])
            domain.dnssec_enabled = snapshot.get("dnssec_enabled")
            domain.latest_source = snapshot.get("source")
            domain.last_successful_check_at = at
            domain.last_check_at = at
            domain.last_outcome = "success"
            if task.origin == "scheduled" and domain.next_check_at is not None:
                interval = next_check_at - at
                due_at = as_utc(domain.next_check_at)
                if due_at <= at:
                    domain.next_check_at = due_at + interval * (
                        (at - due_at) // interval + 1
                    )
            else:
                domain.next_check_at = next_check_at
            domain.updated_at = at
            domain.version += 1
        task.status = "success"
        task.error_code = None
        task.error_message = None
        task.domain_check_id = check.id
        task.result_code = "refreshed"
        task.result_message = None
        task.source_check_id = None
        task.fresh_until = None
        task.completed_at = at
        task.lease_token = None
        task.lease_owner = None
        task.lease_until = None
        task.updated_at = at
        await self._session.flush()
        # 域名若在任务运行期间被软删除，则不再为其生成新的 Outbox 通知，避免产生僵尸待发记录。
        if domain is not None and domain.deleted_at is None:
            if check.changed_fields:
                await self._queue_notifications(
                    task, check, "domain.status_changed", at
                )
            await self._queue_expiration_notifications(task, check, at)
        return self._check_record(check)

    async def complete_if_fresh(
        self,
        task_id: UUID,
        lease_token: UUID | None,
        at: datetime,
        *,
        fresh_after: datetime,
        fresh_until: datetime,
        next_check_at: datetime,
        result_message: str,
    ) -> bool:
        task = await self._locked_task(task_id, lease_token)
        if task is None:
            return False
        latest = (
            await self._session.execute(
                select(DomainCheck.id, DomainCheck.checked_at)
                .where(
                    DomainCheck.managed_domain_id == task.managed_domain_id,
                    DomainCheck.outcome == "success",
                    DomainCheck.snapshot.is_not(None),
                    DomainCheck.checked_at >= fresh_after,
                )
                .order_by(DomainCheck.checked_at.desc(), DomainCheck.id.desc())
                .limit(1)
            )
        ).one_or_none()
        if latest is None:
            return False
        domain = await self._session.get(ManagedDomain, task.managed_domain_id)
        if domain is not None:
            if task.origin == "scheduled" and domain.next_check_at is not None:
                due_at = as_utc(domain.next_check_at)
                if due_at <= at:
                    interval = next_check_at - at
                    domain.next_check_at = due_at + interval * (
                        (at - due_at) // interval + 1
                    )
                    domain.updated_at = at
                    domain.version += 1
            elif domain.monitor_enabled and domain.next_check_at is None:
                # 新建或刚开启监控的域名若首次任务命中新鲜度短路，也需补齐 next_check_at 避免脱离定时调度。
                domain.next_check_at = next_check_at
                domain.updated_at = at
                domain.version += 1
        task.status = "info"
        task.error_code = None
        task.error_message = None
        task.domain_check_id = None
        task.source_check_id = latest.id
        task.result_code = "data_fresh"
        task.result_message = result_message[:512]
        # 新鲜度截止时间应基于上次真实成功检查时间（latest.checked_at）计算，而非本次短路时间。
        ttl = at - fresh_after
        task.fresh_until = (
            as_utc(latest.checked_at) + ttl if ttl > timedelta(0) else fresh_until
        )
        task.completed_at = at
        task.lease_token = None
        task.lease_owner = None
        task.lease_until = None
        task.updated_at = at
        await self._session.flush()
        return True

    async def complete_failure(
        self,
        task_id: UUID,
        lease_token: UUID | None,
        at: datetime,
        duration_ms: int,
        error_code: str,
        error_message: str,
        *,
        retry_at: datetime | None = None,
        next_check_at: datetime | None = None,
    ) -> DomainCheckRecord | None:
        task = await self._locked_task(task_id, lease_token)
        if task is None:
            return None
        check = DomainCheck(
            id=uuid4(),
            managed_domain_id=task.managed_domain_id,
            checked_at=at,
            duration_ms=duration_ms,
            outcome=error_code,
            error_code=error_code,
            error_message=error_message[:512],
            changed_fields=[],
            is_stale=False,
            created_at=at,
        )
        self._session.add(check)
        domain = await self._session.get(ManagedDomain, task.managed_domain_id)
        if domain is not None:
            domain.last_check_at = at
            domain.last_outcome = error_code
            # 首次刷新终态失败时，若监控已开启且 next_check_at 仍为空，必须补齐下次检查时间，
            # 否则该域名会被定时调度器永久忽略。
            if (
                retry_at is None
                and domain.monitor_enabled
                and domain.next_check_at is None
                and next_check_at is not None
            ):
                domain.next_check_at = next_check_at
            domain.updated_at = at
            domain.version += 1
        task.status = "queued" if retry_at is not None else "failed"
        task.domain_check_id = check.id
        task.error_code = error_code
        task.error_message = error_message[:512]
        task.result_code = "failed" if retry_at is None else None
        task.result_message = error_message[:512] if retry_at is None else None
        task.source_check_id = None
        task.fresh_until = None
        task.completed_at = at if retry_at is None else None
        task.available_at = retry_at or task.available_at
        task.lease_token = None
        task.lease_owner = None
        task.lease_until = None
        task.updated_at = at
        await self._session.flush()
        # 仅在终态失败（无后续重试计划）时发送告警，避免瞬态抖动触发重复通知风暴。
        if retry_at is None and domain is not None and domain.deleted_at is None:
            await self._queue_notifications(task, check, "domain.query_failed", at)
        return self._check_record(check)

    async def defer_rate_limited(
        self,
        task_id: UUID,
        lease_token: UUID | None,
        at: datetime,
        retry_at: datetime,
        message: str,
    ) -> bool:
        """Queue endpoint cooldowns without spending attempts or reporting a check."""
        task = await self._locked_task(task_id, lease_token)
        if task is None:
            return False
        task.status = "queued"
        task.attempt_count = max(0, task.attempt_count - 1)
        task.available_at = retry_at
        task.error_code = "rate_limited"
        task.error_message = message[:512]
        task.lease_token = None
        task.lease_owner = None
        task.lease_until = None
        task.updated_at = at
        await self._session.flush()
        return True

    async def _queue_notifications(
        self, task: DomainRefreshTask, check: DomainCheck, event_type: str, at: datetime
    ) -> None:
        rules = (
            (
                await self._session.execute(
                    select(NotificationRule).where(
                        NotificationRule.user_id == task.user_id,
                        NotificationRule.is_enabled.is_(True),
                        # 排除已软删除规则，避免生成永远无法被 Notifier 认领的孤儿 Outbox 记录。
                        NotificationRule.deleted_at.is_(None),
                        NotificationRule.event_type == event_type,
                        or_(
                            NotificationRule.managed_domain_id.is_(None),
                            NotificationRule.managed_domain_id
                            == task.managed_domain_id,
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        domain = await self._session.get(ManagedDomain, task.managed_domain_id)
        domain_fields: dict[str, str] = {}
        if domain is not None:
            domain_fields["domain"] = domain.name_unicode
            if domain.name_unicode != domain.name_ascii:
                domain_fields["domain_ascii"] = domain.name_ascii
        smtp_enabled = await self._smtp_enabled()
        verification_enabled = await self._email_verification_enabled()
        email_eligible = (
            await self._user_email_eligible(task.user_id, verification_enabled)
            if smtp_enabled and any(rule.channel == "email" for rule in rules)
            else False
        )
        for rule in rules:
            if rule.channel == "email" and (not smtp_enabled or not email_eligible):
                continue
            await self._add_outbox(
                rule,
                task,
                check,
                event_type,
                f"{rule.id}:{check.id}:{event_type}",
                {
                    **domain_fields,
                    "domain_id": str(task.managed_domain_id),
                    "check_id": str(check.id),
                    **(
                        {"changed_fields": list(check.changed_fields)}
                        if event_type == "domain.status_changed"
                        else {"error_code": check.error_code or check.outcome}
                    ),
                },
                at,
            )

    async def _queue_expiration_notifications(
        self, task: DomainRefreshTask, check: DomainCheck, at: datetime
    ) -> None:
        snapshot = check.snapshot or {}
        expires_at = self._snapshot_datetime(snapshot.get("registrar_expires_at"))
        if snapshot.get("expiration_status") not in {"active", "grace_period"}:
            return
        if expires_at is None:
            return
        rules = (
            (
                await self._session.execute(
                    select(NotificationRule).where(
                        NotificationRule.user_id == task.user_id,
                        NotificationRule.is_enabled.is_(True),
                        # 排除已软删除规则，与 claim_outbox() 过滤条件保持一致。
                        NotificationRule.deleted_at.is_(None),
                        NotificationRule.event_type == "domain.expiration_warning",
                        or_(
                            NotificationRule.managed_domain_id.is_(None),
                            NotificationRule.managed_domain_id
                            == task.managed_domain_id,
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        domain = await self._session.get(ManagedDomain, task.managed_domain_id)
        domain_fields: dict[str, str] = {}
        if domain is not None:
            domain_fields["domain"] = domain.name_unicode
            if domain.name_unicode != domain.name_ascii:
                domain_fields["domain_ascii"] = domain.name_ascii
        smtp_enabled = await self._smtp_enabled()
        verification_enabled = await self._email_verification_enabled()
        email_eligible = (
            await self._user_email_eligible(task.user_id, verification_enabled)
            if smtp_enabled and any(rule.channel == "email" for rule in rules)
            else False
        )
        for rule in rules:
            if rule.channel == "email" and (not smtp_enabled or not email_eligible):
                continue
            if rule.days_before is not None and expires_at <= at + timedelta(
                days=rule.days_before
            ):
                # 全局规则可匹配多个域名，去重键必须包含 managed_domain_id，
                # 否则同一天到期的其他域名会因唯一约束冲突被静默丢弃。
                await self._add_outbox(
                    rule,
                    task,
                    check,
                    "domain.expiration_warning",
                    f"{rule.id}:{task.managed_domain_id}:{expires_at.date()}:{rule.days_before}",
                    {
                        **domain_fields,
                        "domain_id": str(task.managed_domain_id),
                        "check_id": str(check.id),
                        "expires_at": expires_at.isoformat(),
                        "days_before": rule.days_before,
                    },
                    at,
                )

    async def enqueue_due_expiration_warnings(self, now: datetime, limit: int) -> int:
        """独立于域名刷新周期扫描进入到期提醒窗口的监控域名，避免 days_before < check_interval 时漏报。"""
        smtp_enabled = await self._smtp_enabled()
        rule_query = select(NotificationRule).where(
            NotificationRule.is_enabled.is_(True),
            NotificationRule.deleted_at.is_(None),
            NotificationRule.event_type == "domain.expiration_warning",
            NotificationRule.days_before.is_not(None),
        )
        if not smtp_enabled:
            rule_query = rule_query.where(NotificationRule.channel != "email")
        rules = (await self._session.execute(rule_query)).scalars().all()
        if not rules:
            return 0
        max_days = max(int(rule.days_before or 0) for rule in rules)
        horizon = now + timedelta(days=max_days)
        # 按 500 分片查询用户域名，避免 SQLite 超过单次 IN 绑定变量上限（999）。
        user_ids = list({rule.user_id for rule in rules})
        domains: list[ManagedDomain] = []
        chunk_size = 500
        for start in range(0, len(user_ids), chunk_size):
            batch_users = user_ids[start : start + chunk_size]
            batch_domains = (
                (
                    await self._session.execute(
                        select(ManagedDomain).where(
                            ManagedDomain.user_id.in_(batch_users),
                            ManagedDomain.deleted_at.is_(None),
                            ManagedDomain.monitor_enabled.is_(True),
                            ManagedDomain.expiration_status.in_(
                                ("active", "grace_period")
                            ),
                            ManagedDomain.registrar_expires_at.is_not(None),
                            ManagedDomain.registrar_expires_at <= horizon,
                        )
                    )
                )
                .scalars()
                .all()
            )
            domains.extend(batch_domains)
        if not domains:
            return 0
        domains_by_user: dict[UUID, list[ManagedDomain]] = {}
        for domain in domains:
            domains_by_user.setdefault(domain.user_id, []).append(domain)

        eligible_email_users: set[UUID] = set()
        if smtp_enabled:
            email_user_ids = list(
                {rule.user_id for rule in rules if rule.channel == "email"}
            )
            if email_user_ids:
                verification_enabled = await self._email_verification_enabled()
                for start in range(0, len(email_user_ids), 500):
                    batch_ids = email_user_ids[start : start + 500]
                    user_query = select(AppUser.id).where(
                        AppUser.id.in_(batch_ids),
                        AppUser.email.is_not(None),
                    )
                    if verification_enabled:
                        user_query = user_query.where(
                            AppUser.email_verified_at.is_not(None)
                        )
                    eligible_email_users.update(
                        (await self._session.execute(user_query)).scalars().all()
                    )

        candidates: list[tuple[NotificationRule, ManagedDomain, datetime, str]] = []
        for rule in rules:
            if rule.days_before is None:
                continue
            if rule.channel == "email" and rule.user_id not in eligible_email_users:
                continue
            deadline = now + timedelta(days=rule.days_before)
            for domain in domains_by_user.get(rule.user_id, ()):
                if (
                    rule.managed_domain_id is not None
                    and rule.managed_domain_id != domain.id
                ):
                    continue
                if domain.registrar_expires_at is None:
                    continue
                expires_at = as_utc(domain.registrar_expires_at)
                if expires_at > deadline:
                    continue
                dedup_key = (
                    f"{rule.id}:{domain.id}:{expires_at.date()}:{rule.days_before}"
                )
                candidates.append((rule, domain, expires_at, dedup_key))
        if not candidates:
            return 0

        # 按批查询已有去重键并在攒满 limit 后提前停止，避免单次大 IN 查询触发 SQLite 绑定变量上限。
        pending: list[tuple[NotificationRule, ManagedDomain, datetime, str]] = []
        chunk_size = 500
        for start in range(0, len(candidates), chunk_size):
            batch = candidates[start : start + chunk_size]
            batch_keys = {item[3] for item in batch}
            existing_keys = set(
                (
                    await self._session.execute(
                        select(NotificationOutbox.deduplication_key).where(
                            NotificationOutbox.deduplication_key.in_(batch_keys)
                        )
                    )
                )
                .scalars()
                .all()
            )
            for item in batch:
                if item[3] not in existing_keys:
                    pending.append(item)
                    if len(pending) >= limit:
                        break
            if len(pending) >= limit:
                break
        if not pending:
            return 0

        enqueued = 0
        latest_checks: dict[UUID, UUID | None] = {}
        for rule, domain, expires_at, dedup_key in pending:
            if domain.id not in latest_checks:
                latest_checks[domain.id] = await self._session.scalar(
                    select(DomainCheck.id)
                    .where(
                        DomainCheck.managed_domain_id == domain.id,
                        DomainCheck.outcome == "success",
                    )
                    .order_by(DomainCheck.checked_at.desc(), DomainCheck.id.desc())
                    .limit(1)
                )
            check_id = latest_checks[domain.id]
            if check_id is None:
                continue
            payload = {
                "domain": domain.name_unicode,
                "domain_id": str(domain.id),
                "check_id": str(check_id),
                "expires_at": expires_at.isoformat(),
                "days_before": rule.days_before,
            }
            if domain.name_unicode != domain.name_ascii:
                payload["domain_ascii"] = domain.name_ascii
            if await self._insert_outbox(
                rule=rule,
                domain_id=domain.id,
                check_id=check_id,
                event_type="domain.expiration_warning",
                deduplication_key=dedup_key,
                payload=payload,
                at=now,
            ):
                enqueued += 1
        return enqueued

    async def _smtp_enabled(self) -> bool:
        value = await self._session.scalar(
            select(GlobalSetting.value).where(GlobalSetting.key == "smtp_enabled")
        )
        return value is None or value == "true"

    async def _email_verification_enabled(self) -> bool:
        value = await self._session.scalar(
            select(GlobalSetting.value).where(
                GlobalSetting.key == "email_verification_enabled"
            )
        )
        return value is not None and value.strip().lower() == "true"

    async def _user_email_eligible(
        self, user_id: UUID, verification_enabled: bool
    ) -> bool:
        query = select(AppUser.id).where(
            AppUser.id == user_id,
            AppUser.email.is_not(None),
        )
        if verification_enabled:
            query = query.where(AppUser.email_verified_at.is_not(None))
        return await self._session.scalar(query) is not None

    async def _add_outbox(
        self,
        rule: NotificationRule,
        task: DomainRefreshTask,
        check: DomainCheck,
        event_type: str,
        deduplication_key: str,
        payload: dict,
        at: datetime,
    ) -> None:
        await self._insert_outbox(
            rule=rule,
            domain_id=task.managed_domain_id,
            check_id=check.id,
            event_type=event_type,
            deduplication_key=deduplication_key,
            payload=payload,
            at=at,
        )

    async def _insert_outbox(
        self,
        *,
        rule: NotificationRule,
        domain_id: UUID,
        check_id: UUID,
        event_type: str,
        deduplication_key: str,
        payload: dict,
        at: datetime,
    ) -> bool:
        outbox_id = uuid4()
        envelope = {
            "id": str(outbox_id),
            "type": event_type,
            "api_version": "2026-08-30",
            "created_at": at.isoformat().replace("+00:00", "Z"),
            "data": payload,
        }
        if rule.channel == "webhook":
            envelope["webhook"] = {
                "id": str(rule.id),
                "name": rule.webhook_name,
            }
        try:
            async with self._session.begin_nested():
                self._session.add(
                    NotificationOutbox(
                        id=outbox_id,
                        notification_rule_id=rule.id,
                        managed_domain_id=domain_id,
                        domain_check_id=check_id,
                        deduplication_key=deduplication_key,
                        event_type=event_type,
                        payload=envelope,
                        status="pending",
                        attempt_count=0,
                        available_at=at,
                        created_at=at,
                        updated_at=at,
                    )
                )
                await self._session.flush()
        except IntegrityError:
            return False
        return True

    async def list_checks(
        self,
        domain_id: UUID,
        page: int,
        page_size: int,
        outcome: str | None,
        checked_from: datetime | None,
        checked_to: datetime | None,
    ) -> CheckPage:
        filters = [DomainCheck.managed_domain_id == domain_id]
        if outcome is not None:
            filters.append(DomainCheck.outcome == outcome)
        if checked_from is not None:
            filters.append(DomainCheck.checked_at >= checked_from)
        if checked_to is not None:
            filters.append(DomainCheck.checked_at <= checked_to)
        total = await self._session.scalar(
            select(func.count()).select_from(DomainCheck).where(*filters)
        )
        rows = (
            (
                await self._session.execute(
                    select(DomainCheck)
                    .where(*filters)
                    .order_by(DomainCheck.checked_at.desc(), DomainCheck.id)
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            )
            .scalars()
            .all()
        )
        return CheckPage(
            items=[self._check_record(row) for row in rows],
            total=total or 0,
            page=page,
            page_size=page_size,
        )

    async def get_check(
        self, domain_id: UUID, check_id: UUID
    ) -> DomainCheckRecord | None:
        result = await self._session.execute(
            select(DomainCheck).where(
                DomainCheck.id == check_id, DomainCheck.managed_domain_id == domain_id
            )
        )
        row = result.scalar_one_or_none()
        return self._check_record(row) if row is not None else None

    async def get_check_raw_response(
        self, domain_id: UUID, check_id: UUID
    ) -> DomainCheckRawResponseRecord | None:
        result = await self._session.execute(
            select(LookupRecord)
            .join(DomainCheck, DomainCheck.lookup_record_id == LookupRecord.id)
            .where(
                DomainCheck.id == check_id,
                DomainCheck.managed_domain_id == domain_id,
            )
        )
        row = result.scalar_one_or_none()
        if row is None:
            return None
        try:
            decoded = decode_stored_raw_response(
                row.payload, row.payload_codec, row.schema_version
            )
        except Exception:  # noqa: BLE001 - 损坏或过时的归档报文按不可用处理，避免抛出 500
            return None
        return DomainCheckRawResponseRecord(
            protocol=decoded.protocol,
            endpoint=decoded.endpoint,
            fetched_at=decoded.fetched_at,
            status_code=decoded.status_code,
            content_type=decoded.content_type,
            body=decoded.body,
        )

    async def _locked_task(
        self, task_id: UUID, lease_token: UUID | None
    ) -> DomainRefreshTask | None:
        domain_id = await self._session.scalar(
            select(DomainRefreshTask.managed_domain_id).where(
                DomainRefreshTask.id == task_id
            )
        )
        if domain_id is None:
            return None
        await self._lock_domain(domain_id)
        result = await self._session.execute(
            select(DomainRefreshTask)
            .where(
                DomainRefreshTask.id == task_id,
                DomainRefreshTask.status == "running",
                DomainRefreshTask.lease_token == lease_token,
            )
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def _previous_success_snapshot(self, domain_id: UUID) -> dict | None:
        result = await self._session.execute(
            select(DomainCheck.snapshot)
            .where(
                DomainCheck.managed_domain_id == domain_id,
                DomainCheck.outcome == "success",
                DomainCheck.snapshot.is_not(None),
            )
            .order_by(DomainCheck.checked_at.desc(), DomainCheck.id.desc())
            .limit(1)
        )
        snapshot = result.scalar_one_or_none()
        return dict(snapshot) if snapshot is not None else None

    @staticmethod
    def _snapshot_hash(snapshot: dict) -> str:
        payload = json.dumps(
            snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        return sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _changed_fields(previous: dict | None, current: dict) -> list[str]:
        if previous is None:
            return []
        monitored_fields = (
            "registrar",
            "statuses",
            "registered_at",
            "expires_at",
            "registry_expires_at",
            "registrar_expires_at",
            "expiration_status",
            "updated_at",
            "nameservers",
            "dnssec_enabled",
        )
        return [
            field
            for field in monitored_fields
            if previous.get(field) != current.get(field)
        ]

    @staticmethod
    def _snapshot_datetime(value: object) -> datetime | None:
        """将快照时间统一归一化为 UTC aware datetime。

        SQLite 写入 DateTime(timezone=True) 时会剥离时区偏移，若不先折算为 UTC 会导致时间静默漂移；
        同时对无时区输入按既有约定补齐 UTC，避免与 aware 时间比较时抛出 TypeError。
        """
        if value is None:
            return None
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value)
        else:
            raise TypeError("snapshot datetime fields must be RFC 3339 timestamps")
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    @staticmethod
    def _task_record(task: DomainRefreshTask, domain_name: str) -> RefreshTaskRecord:
        return RefreshTaskRecord(
            id=task.id,
            user_id=task.user_id,
            domain_id=task.managed_domain_id,
            domain_name=domain_name,
            status=task.status,
            origin=task.origin,
            force_refresh=task.force_refresh,
            attempt_count=task.attempt_count,
            created_at=as_utc(task.created_at),
            updated_at=as_utc(task.updated_at),
            started_at=as_utc(task.started_at),
            completed_at=as_utc(task.completed_at),
            check_id=task.domain_check_id,
            error_code=task.error_code,
            error_message=task.error_message,
            available_at=as_utc(task.available_at),
            max_attempts=task.max_attempts,
            lease_token=task.lease_token,
            result_code=task.result_code,
            result_message=task.result_message,
            source_check_id=task.source_check_id,
            fresh_until=as_utc(task.fresh_until),
        )

    @staticmethod
    def _check_record(check: DomainCheck) -> DomainCheckRecord:
        return DomainCheckRecord(
            id=check.id,
            domain_id=check.managed_domain_id,
            checked_at=as_utc(check.checked_at),
            outcome=check.outcome,
            duration_ms=check.duration_ms,
            error_code=check.error_code,
            error_message=check.error_message,
            protocol=check.protocol,
            source=check.source,
            snapshot=dict(check.snapshot) if check.snapshot is not None else None,
            changed_fields=list(check.changed_fields),
            is_stale=check.is_stale,
            created_at=as_utc(check.created_at),
            has_raw_response=check.lookup_record_id is not None,
        )
