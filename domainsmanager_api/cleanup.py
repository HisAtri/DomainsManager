"""Explicit, opt-in cleanup for expired operational records."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from domainsmanager_api.settings import get_settings
from domainsmanager_persistence.db import create_engine, create_session_factory
from domainsmanager_persistence.models import (
    AntiBotEscapeToken,
    AuthRefreshToken,
    AuthSession,
    DomainCheck,
    DomainRefreshTask,
    EmailVerificationChallenge,
    EndpointRequestGate,
    IdempotencyRecord,
    LookupCacheHead,
    LookupRecord,
    LookupRefreshLease,
    ManagedDomain,
    NotificationOutbox,
    OAuthAuthorizationAttempt,
    SecurityAuditEvent,
)

TARGETS = (
    "sessions",
    "refresh_tokens",
    "idempotency",
    "tasks",
    "notifications",
    "audit",
    "leases",
    "email_verifications",
    "oauth_attempts",
    "escape_tokens",
    "endpoint_gates",
    "checks",
    "lookup_records",
)
# 按外键与引用依赖拓扑排序执行删除，避免同一次清理先删 checks 后因仍被 tasks/notifications 引用而漏删。
_EXECUTION_ORDER = (
    "tasks",
    "notifications",
    "checks",
    "lookup_records",
    "sessions",
    "refresh_tokens",
    "idempotency",
    "audit",
    "leases",
    "email_verifications",
    "oauth_attempts",
    "escape_tokens",
    "endpoint_gates",
)
TERMINAL_TASK_STATUSES = ("success", "info", "warning", "failed")
TERMINAL_NOTIFICATION_STATUSES = ("sent", "dead_letter", "skipped")


@dataclass(frozen=True, slots=True)
class CleanupResult:
    target: str
    count: int


def parse_before(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be an ISO-8601 timestamp") from error
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("must include a timezone")
    return parsed.astimezone(UTC)


def cleanup_statements(
    before: datetime, *, now: datetime | None = None
) -> dict[str, object]:
    effective_now = now or datetime.now(UTC)
    # 保护处于到期预警生命周期（active / grace_period）或注册商到期日仍在未来的未删除域名已发去重记录：
    # 调度器与任务后处理会对 expiration_status IN ('active', 'grace_period') 生成到期预警，
    # 域名进入宽限期后 registrar_expires_at 已早于 effective_now，仅按时间过滤会误删去重键导致下一轮重复告警。
    active_expiration_dedup = (
        (NotificationOutbox.event_type == "domain.expiration_warning")
        & (NotificationOutbox.status == "sent")
        & exists().where(
            ManagedDomain.id == NotificationOutbox.managed_domain_id,
            ManagedDomain.deleted_at.is_(None),
            ManagedDomain.registrar_expires_at.is_not(None),
            or_(
                ManagedDomain.registrar_expires_at > effective_now,
                ManagedDomain.expiration_status.in_(("active", "grace_period")),
            ),
        )
    )
    # 保护每个活跃（未软删除）域名最新一条成功检查记录：到期提醒与状态变更对比均依赖最新成功快照，
    # 若因长周期或连续失败导致该记录早于清理截止时间，误删会造成永久漏发到期告警与变更通知。
    newer_success_check = aliased(DomainCheck)
    latest_active_success_check = (
        (DomainCheck.outcome == "success")
        & exists().where(
            ManagedDomain.id == DomainCheck.managed_domain_id,
            ManagedDomain.deleted_at.is_(None),
        )
        & ~exists().where(
            newer_success_check.managed_domain_id == DomainCheck.managed_domain_id,
            newer_success_check.outcome == "success",
            or_(
                newer_success_check.checked_at > DomainCheck.checked_at,
                (newer_success_check.checked_at == DomainCheck.checked_at)
                & (newer_success_check.id > DomainCheck.id),
            ),
        )
    )
    return {
        "sessions": AuthSession.absolute_expires_at < before,
        "refresh_tokens": AuthRefreshToken.expires_at < before,
        "idempotency": IdempotencyRecord.expires_at < before,
        "tasks": (DomainRefreshTask.completed_at < before)
        & DomainRefreshTask.status.in_(TERMINAL_TASK_STATUSES),
        # 保留尚未过期域名的已发送到期预警去重键，避免清理后下次调度周期重复告警。
        "notifications": (NotificationOutbox.updated_at < before)
        & NotificationOutbox.status.in_(TERMINAL_NOTIFICATION_STATUSES)
        & ~active_expiration_dedup,
        "audit": SecurityAuditEvent.occurred_at < before,
        "leases": LookupRefreshLease.lease_until < before,
        "email_verifications": EmailVerificationChallenge.expires_at < before,
        "oauth_attempts": OAuthAuthorizationAttempt.expires_at < before,
        "escape_tokens": or_(
            AntiBotEscapeToken.expires_at < before,
            AntiBotEscapeToken.revoked_at < before,
            AntiBotEscapeToken.consumed_at < before,
        ),
        "endpoint_gates": (EndpointRequestGate.updated_at < before)
        & or_(
            EndpointRequestGate.blocked_until.is_(None),
            EndpointRequestGate.blocked_until < before,
        )
        & or_(
            EndpointRequestGate.lease_until.is_(None),
            EndpointRequestGate.lease_until < before,
        ),
        # 同时排除被刷新任务、通知 Outbox 引用的记录，以及活跃域名最新一条成功检查快照。
        "checks": (DomainCheck.checked_at < before)
        & ~exists().where(DomainRefreshTask.domain_check_id == DomainCheck.id)
        & ~exists().where(DomainRefreshTask.source_check_id == DomainCheck.id)
        & ~exists().where(NotificationOutbox.domain_check_id == DomainCheck.id)
        & ~latest_active_success_check,
        # 仅清理已过期且不再被缓存头或检查记录引用的原始查询快照，控制存储无限增长。
        "lookup_records": (LookupRecord.fresh_until < before)
        & ~exists().where(LookupCacheHead.record_id == LookupRecord.id)
        & ~exists().where(DomainCheck.lookup_record_id == LookupRecord.id),
    }


def cleanup_models() -> dict[str, type]:
    return {
        "sessions": AuthSession,
        "refresh_tokens": AuthRefreshToken,
        "idempotency": IdempotencyRecord,
        "tasks": DomainRefreshTask,
        "notifications": NotificationOutbox,
        "audit": SecurityAuditEvent,
        "leases": LookupRefreshLease,
        "email_verifications": EmailVerificationChallenge,
        "oauth_attempts": OAuthAuthorizationAttempt,
        "escape_tokens": AntiBotEscapeToken,
        "endpoint_gates": EndpointRequestGate,
        "checks": DomainCheck,
        "lookup_records": LookupRecord,
    }


async def run_cleanup(
    sessions: async_sessionmaker[AsyncSession],
    *,
    before: datetime,
    targets: Sequence[str],
    apply: bool,
    now: datetime | None = None,
) -> list[CleanupResult]:
    selected = tuple(dict.fromkeys(targets))
    unknown = set(selected) - set(TARGETS)
    if unknown:
        raise ValueError(f"unknown cleanup targets: {sorted(unknown)}")
    ordered = tuple(target for target in _EXECUTION_ORDER if target in selected)
    statements = cleanup_statements(before, now=now)
    models = cleanup_models()
    results: list[CleanupResult] = []
    async with sessions() as session, session.begin():
        for target in ordered:
            model = models[target]
            condition = statements[target]
            if apply:
                result = await session.execute(delete(model).where(condition))
                count = max(0, int(result.rowcount or 0))
            else:
                count = int(
                    (
                        await session.scalar(
                            select(func.count()).select_from(model).where(condition)
                        )
                    )
                    or 0
                )
            results.append(CleanupResult(target=target, count=count))
    return results


async def run_from_args(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = create_engine(settings.database_config())
    try:
        results = await run_cleanup(
            create_session_factory(engine),
            before=args.before,
            targets=args.targets,
            apply=args.apply,
        )
    finally:
        await engine.dispose()
    mode = "applied" if args.apply else "dry-run"
    for result in results:
        print(f"{mode} {result.target}: {result.count}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean expired DomainsManager records")
    parser.add_argument("--before", required=True, type=parse_before)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("targets", choices=TARGETS, nargs="+")
    raise SystemExit(asyncio.run(run_from_args(parser.parse_args())))
