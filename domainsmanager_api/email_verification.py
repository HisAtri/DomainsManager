from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_api.global_setting_registry import GLOBAL_SETTING_BY_KEY
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.models import (
    AppUser,
    EmailVerificationChallenge,
    GlobalSetting,
)

TOKEN_TTL = timedelta(minutes=30)
RESEND_COOLDOWN = timedelta(seconds=60)


async def setting_values(
    session: AsyncSession, settings: Settings
) -> dict[str, object]:
    keys = ("email_verification_enabled", "email_domain_allowlist", "site_url")
    rows = {
        row.key: row.value
        for row in (
            await session.execute(
                select(GlobalSetting).where(GlobalSetting.key.in_(keys))
            )
        ).scalars()
    }
    result: dict[str, object] = {}
    for key in keys:
        definition = GLOBAL_SETTING_BY_KEY[key]
        if key not in rows:
            result[key] = definition.default(settings)
        elif definition.kind == "boolean":
            # 数据库中布尔配置以字符串 "true"/"false" 存储，必须显式转换避免 bool("false") == True。
            result[key] = rows[key].strip().lower() == "true"
        else:
            result[key] = rows[key]
    return result


def validate_site_url(value: str) -> str:
    parsed = urlparse(value.strip())
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "site URL must be an absolute HTTP(S) URL without credentials, query, or fragment"
        )
    return value.strip().rstrip("/")


def validate_allowlist(email: str, raw: str) -> None:
    entries = [line.strip().lower() for line in raw.splitlines() if line.strip()]
    if not entries:
        return
    domain = "@" + email.rsplit("@", 1)[-1].lower()
    if domain not in entries:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "email_domain_not_allowed",
                "message": "email domain is not allowed",
            },
        )


def prepare(site_url: str) -> tuple[str, str]:
    """生成一次性验证令牌与链接，便于先发送邮件、成功后再落库，避免发信失败污染状态与冷却。"""
    token = secrets.token_urlsafe(32)
    return token, f"{site_url}/email/verify#token={token}"


async def reserve_challenge(
    session: AsyncSession,
    *,
    user_id: UUID,
    email: str,
    token: str,
) -> UUID | None:
    """原子校验重发冷却并预占验证挑战记录，阻断并发发信竞态。

    在发起外部 SMTP 网络 I/O 之前即完成冷却检查与 challenge 落库（不提前改动 pending_email），
    使同一用户的并发请求在第一封邮件发出前即被 60 秒冷却拦截；若外部发信失败则由调用方回滚删除预占记录。
    """
    # 通过更新非主键列在 PostgreSQL 获取 FOR NO KEY UPDATE 行锁（不阻塞子表外键插入）、
    # 在 SQLite 升级写锁，串行化单用户预占。
    await session.execute(
        update(AppUser)
        .where(AppUser.id == user_id)
        .values(updated_at=AppUser.updated_at)
    )
    if not await resend_available(session, user_id):
        await session.rollback()
        return None
    now = datetime.now(UTC)
    challenge_id = uuid4()
    session.add(
        EmailVerificationChallenge(
            id=challenge_id,
            user_id=user_id,
            email=email,
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            created_at=now,
            expires_at=now + TOKEN_TTL,
        )
    )
    await session.commit()
    return challenge_id


async def finalize_challenge(
    session: AsyncSession,
    *,
    user_id: UUID,
    email: str,
) -> None:
    """发信成功后更新待验证邮箱（不提前清空原已验证邮箱的 email_verified_at）。"""
    now = datetime.now(UTC)
    await session.execute(
        update(AppUser)
        .where(AppUser.id == user_id)
        .values(pending_email=email, updated_at=now)
    )


async def release_challenge(session: AsyncSession, *, challenge_id: UUID) -> None:
    """发信失败时删除刚预占的挑战记录，避免失败请求消耗重发冷却或留下无效令牌。"""
    await session.execute(
        delete(EmailVerificationChallenge).where(
            EmailVerificationChallenge.id == challenge_id
        )
    )
    await session.commit()


async def begin(
    session: AsyncSession,
    *,
    user_id: UUID,
    email: str,
    site_url: str,
    token: str | None = None,
) -> str:
    now = datetime.now(UTC)
    effective_token = token or secrets.token_urlsafe(32)
    session.add(
        EmailVerificationChallenge(
            id=uuid4(),
            user_id=user_id,
            email=email,
            token_hash=hashlib.sha256(effective_token.encode()).hexdigest(),
            created_at=now,
            expires_at=now + TOKEN_TTL,
        )
    )
    # 仅记录 pending_email，不提前清空原已验证邮箱的 email_verified_at，待新邮箱确认后再替换。
    await session.execute(
        update(AppUser)
        .where(AppUser.id == user_id)
        .values(pending_email=email, updated_at=now)
    )
    await session.commit()
    return f"{site_url}/email/verify#token={effective_token}"


async def record_pending_email(
    session: AsyncSession, *, user_id: UUID, email: str
) -> None:
    """仅记录待验证邮箱而不创建挑战记录，供注册时发信失败后引导用户随时重发。"""
    now = datetime.now(UTC)
    # 仅记录 pending_email，不提前清空原已验证邮箱的 email_verified_at，待新邮箱确认后再替换。
    await session.execute(
        update(AppUser)
        .where(AppUser.id == user_id)
        .values(pending_email=email, updated_at=now)
    )
    await session.commit()


async def resend_available(session: AsyncSession, user_id: UUID) -> bool:
    latest = await session.scalar(
        select(EmailVerificationChallenge.created_at)
        .where(
            EmailVerificationChallenge.user_id == user_id,
            EmailVerificationChallenge.consumed_at.is_(None),
        )
        .order_by(EmailVerificationChallenge.created_at.desc())
        .limit(1)
    )
    if latest is not None and latest.tzinfo is None:
        latest = latest.replace(tzinfo=UTC)
    return latest is None or latest <= datetime.now(UTC) - RESEND_COOLDOWN


async def confirm(session: AsyncSession, token: str) -> AppUser:
    now = datetime.now(UTC)
    row = (
        await session.execute(
            select(EmailVerificationChallenge)
            .where(
                EmailVerificationChallenge.token_hash
                == hashlib.sha256(token.encode()).hexdigest(),
                EmailVerificationChallenge.expires_at >= now,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_email_verification_token",
                "message": "verification link is invalid or expired",
            },
        )
    if row.consumed_at is not None:
        replacement_id = await session.scalar(
            select(EmailVerificationChallenge.id).where(
                EmailVerificationChallenge.user_id == row.user_id,
                EmailVerificationChallenge.email == row.email,
                EmailVerificationChallenge.created_at == row.consumed_at,
                EmailVerificationChallenge.id != row.id,
            )
        )
        if replacement_id is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "invalid_email_verification_token",
                    "message": "verification link is invalid or expired",
                },
            )
    user = await session.get(AppUser, row.user_id, with_for_update=True)
    # Older releases marked every previous challenge as consumed whenever a
    # replacement message was requested.  The matching replacement timestamp
    # above distinguishes that legacy invalidation from a successful use.  It
    # is safe to recover only while the exact same address remains pending.
    # 仅允许未封禁的活跃账号完成邮箱确认，并复核当前邮箱域名白名单以防旧链接绕过策略变更。
    if (
        user is None
        or not user.is_active
        or user.banned_at is not None
        or user.pending_email != row.email
    ):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_email_verification_token",
                "message": "verification link is no longer valid",
            },
        )
    allowlist_value = await session.scalar(
        select(GlobalSetting.value).where(GlobalSetting.key == "email_domain_allowlist")
    )
    if allowlist_value:
        validate_allowlist(row.email, allowlist_value)
    user.email, user.pending_email, user.email_verified_at, user.updated_at = (
        row.email,
        None,
        now,
        now,
    )
    row.consumed_at = now
    await session.commit()
    return user
