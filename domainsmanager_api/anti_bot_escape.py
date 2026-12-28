"""反机器人逃生登录令牌服务。

用于在图形验证码、Turnstile 密钥配置错误或外部验证服务异常时提供受控的登录兜底：
- persistent_admin：管理员在安全设置中配置的长期随机子路径，仅允许绑定管理员免除反机器人验证登录；
- one_time_emergency：由独立运维命令 appctl 生成的 15 分钟一次性随机子路径，不限登录用户，
  登录成功后原子消费，避免遗留长期免验证后门。
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_api.email_verification import validate_site_url
from domainsmanager_persistence.models import (
    AntiBotEscapeToken,
    AppUser,
    SecurityAuditEvent,
)

PERSISTENT_ADMIN_KIND = "persistent_admin"
ONE_TIME_EMERGENCY_KIND = "one_time_emergency"
ONE_TIME_ESCAPE_TTL = timedelta(minutes=15)


def hash_escape_token(token: str) -> str:
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()


def build_escape_path(token: str) -> str:
    return f"/escape/{token}"


def build_escape_url(token: str, site_url: str | None) -> str | None:
    if not site_url or not site_url.strip():
        return None
    try:
        clean = validate_site_url(site_url)
    except ValueError:
        return None
    return f"{clean}{build_escape_path(token)}"


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def list_active_admins(session: AsyncSession) -> list[AppUser]:
    return list(
        (
            await session.execute(
                select(AppUser)
                .where(
                    AppUser.role == "admin",
                    AppUser.is_active.is_(True),
                    AppUser.banned_at.is_(None),
                )
                .order_by(AppUser.created_at.asc(), AppUser.id.asc())
            )
        )
        .scalars()
        .all()
    )


async def get_persistent_escape(
    session: AsyncSession,
) -> tuple[AntiBotEscapeToken, AppUser] | None:
    row = await session.scalar(
        select(AntiBotEscapeToken)
        .where(
            AntiBotEscapeToken.kind == PERSISTENT_ADMIN_KIND,
            AntiBotEscapeToken.revoked_at.is_(None),
            AntiBotEscapeToken.consumed_at.is_(None),
        )
        .order_by(AntiBotEscapeToken.created_at.desc())
        .limit(1)
    )
    if row is None or row.target_user_id is None or not row.token_value:
        return None
    user = await session.get(AppUser, row.target_user_id)
    if (
        user is None
        or user.role != "admin"
        or not user.is_active
        or user.banned_at is not None
    ):
        return None
    return row, user


async def upsert_persistent_escape(
    session: AsyncSession,
    *,
    target_user_id: UUID,
    actor_user_id: UUID,
    regenerate: bool,
    request_id: str | None,
) -> tuple[AntiBotEscapeToken, AppUser]:
    user = await session.get(AppUser, target_user_id)
    if (
        user is None
        or user.role != "admin"
        or not user.is_active
        or user.banned_at is not None
    ):
        raise ValueError("escape login target must be an active administrator")

    now = datetime.now(UTC)
    existing = await get_persistent_escape(session)
    if existing is not None and not regenerate:
        row, _ = existing
        row.target_user_id = user.id
        session.add(
            SecurityAuditEvent(
                id=uuid4(),
                actor_user_id=actor_user_id,
                event_type="admin.anti_bot_escape_updated",
                target_type="anti_bot_escape_token",
                target_id=row.id,
                request_id=request_id,
                event_metadata={
                    "target_user_id": str(user.id),
                    "regenerated": False,
                },
                occurred_at=now,
            )
        )
        await session.commit()
        return row, user

    await session.execute(
        update(AntiBotEscapeToken)
        .where(
            AntiBotEscapeToken.kind == PERSISTENT_ADMIN_KIND,
            AntiBotEscapeToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    raw_token = secrets.token_urlsafe(32)
    row = AntiBotEscapeToken(
        id=uuid4(),
        kind=PERSISTENT_ADMIN_KIND,
        token_hash=hash_escape_token(raw_token),
        token_value=raw_token,
        target_user_id=user.id,
        created_by_user_id=actor_user_id,
        expires_at=None,
        consumed_at=None,
        revoked_at=None,
        created_at=now,
    )
    session.add(row)
    session.add(
        SecurityAuditEvent(
            id=uuid4(),
            actor_user_id=actor_user_id,
            event_type="admin.anti_bot_escape_updated",
            target_type="anti_bot_escape_token",
            target_id=row.id,
            request_id=request_id,
            event_metadata={
                "target_user_id": str(user.id),
                "regenerated": True,
            },
            occurred_at=now,
        )
    )
    await session.commit()
    return row, user


async def revoke_persistent_escape(
    session: AsyncSession,
    *,
    actor_user_id: UUID,
    request_id: str | None,
) -> None:
    now = datetime.now(UTC)
    result = await session.execute(
        update(AntiBotEscapeToken)
        .where(
            AntiBotEscapeToken.kind == PERSISTENT_ADMIN_KIND,
            AntiBotEscapeToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    if result.rowcount:
        session.add(
            SecurityAuditEvent(
                id=uuid4(),
                actor_user_id=actor_user_id,
                event_type="admin.anti_bot_escape_revoked",
                target_type="anti_bot_escape_token",
                target_id=None,
                request_id=request_id,
                event_metadata={},
                occurred_at=now,
            )
        )
    await session.commit()


async def create_one_time_escape(
    session: AsyncSession,
    *,
    ttl: timedelta = ONE_TIME_ESCAPE_TTL,
) -> tuple[str, AntiBotEscapeToken]:
    now = datetime.now(UTC)
    raw_token = secrets.token_urlsafe(32)
    row = AntiBotEscapeToken(
        id=uuid4(),
        kind=ONE_TIME_EMERGENCY_KIND,
        token_hash=hash_escape_token(raw_token),
        token_value=None,
        target_user_id=None,
        created_by_user_id=None,
        expires_at=now + ttl,
        consumed_at=None,
        revoked_at=None,
        created_at=now,
    )
    session.add(row)
    session.add(
        SecurityAuditEvent(
            id=uuid4(),
            actor_user_id=None,
            event_type="cli.anti_bot_escape_created",
            target_type="anti_bot_escape_token",
            target_id=row.id,
            request_id=None,
            event_metadata={"expires_at": (now + ttl).isoformat()},
            occurred_at=now,
        )
    )
    await session.commit()
    return raw_token, row


async def validate_escape_login(
    session: AsyncSession,
    *,
    token: str,
    username: str,
) -> AntiBotEscapeToken | None:
    cleaned = token.strip()
    if not cleaned:
        return None
    now = datetime.now(UTC)
    row = await session.scalar(
        select(AntiBotEscapeToken).where(
            AntiBotEscapeToken.token_hash == hash_escape_token(cleaned),
            AntiBotEscapeToken.revoked_at.is_(None),
            AntiBotEscapeToken.consumed_at.is_(None),
        )
    )
    if row is None:
        return None
    expires_at = _as_utc(row.expires_at)
    if expires_at is not None and expires_at <= now:
        return None
    if row.kind == PERSISTENT_ADMIN_KIND:
        if row.target_user_id is None:
            return None
        user = await session.get(AppUser, row.target_user_id)
        if (
            user is None
            or user.role != "admin"
            or not user.is_active
            or user.banned_at is not None
        ):
            return None
        if user.username_normalized != username.strip().casefold():
            return None
    return row


async def finalize_escape_login(
    session: AsyncSession,
    *,
    token_id: UUID,
    token_kind: str,
    user_id: UUID,
    request_id: str | None,
) -> bool:
    now = datetime.now(UTC)
    if token_kind == ONE_TIME_EMERGENCY_KIND:
        # 一次性应急逃生令牌在登录成功后以条件更新原子消费，阻止并发重放。
        consumed = await session.execute(
            update(AntiBotEscapeToken)
            .where(
                AntiBotEscapeToken.id == token_id,
                AntiBotEscapeToken.consumed_at.is_(None),
                AntiBotEscapeToken.revoked_at.is_(None),
                AntiBotEscapeToken.expires_at > now,
            )
            .values(consumed_at=now)
            .execution_options(synchronize_session=False)
        )
        if consumed.rowcount != 1:
            await session.rollback()
            return False
    elif token_kind == PERSISTENT_ADMIN_KIND:
        # 复核长期逃生令牌在密码校验期间未被停用，消除极窄的 TOCTOU 竞态窗口。
        still_active = await session.scalar(
            select(AntiBotEscapeToken.id).where(
                AntiBotEscapeToken.id == token_id,
                AntiBotEscapeToken.kind == PERSISTENT_ADMIN_KIND,
                AntiBotEscapeToken.revoked_at.is_(None),
            )
        )
        if still_active is None:
            return False
    session.add(
        SecurityAuditEvent(
            id=uuid4(),
            actor_user_id=user_id,
            event_type="auth.escape_login.succeeded",
            target_type="anti_bot_escape_token",
            target_id=token_id,
            request_id=request_id,
            event_metadata={"kind": token_kind},
            occurred_at=now,
        )
    )
    await session.commit()
    return True
