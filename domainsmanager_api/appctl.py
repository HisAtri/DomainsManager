"""独立运维控制 CLI（appctl）。

与 API/Worker 复用同一套 Settings 与数据库配置，避免依赖主进程 stdin，
在单进程、多 Worker（uvicorn --workers）、systemd 与容器环境下均可获得一致结果。
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_api.anti_bot_escape import (
    build_escape_path,
    build_escape_url,
    create_one_time_escape,
)
from domainsmanager_api.resources import create_resources
from domainsmanager_api.settings import Settings, get_settings
from domainsmanager_application.security import (
    InvalidPasswordError,
    InvalidUsernameError,
    PasswordService,
    normalize_username,
    validate_password,
)
from domainsmanager_persistence.models import (
    AppUser,
    AuthRefreshToken,
    AuthSession,
    GlobalSetting,
    ManagedDomain,
    SecurityAuditEvent,
)

OutputFn = Callable[[str], None]


def _serialize_user(user: AppUser, domain_count: int = 0) -> dict[str, object]:
    status = "banned" if user.banned_at is not None or not user.is_active else "active"
    return {
        "id": str(user.id),
        "username": user.username,
        "email": user.email,
        "email_verified_at": (
            user.email_verified_at.isoformat()
            if user.email_verified_at is not None
            else None
        ),
        "role": user.role,
        "status": status,
        "domain_count": domain_count,
        "last_login_at": (
            user.last_login_at.isoformat() if user.last_login_at is not None else None
        ),
        "created_at": user.created_at.isoformat(),
        "updated_at": user.updated_at.isoformat(),
    }


def _emit_user(data: dict[str, object], *, as_json: bool, output: OutputFn) -> None:
    if as_json:
        output(json.dumps(data, separators=(",", ":")))
        return
    output(f"ID:       {data['id']}")
    output(f"Username: {data['username']}")
    output(f"Email:    {data['email'] or '-'}")
    output(f"Role:     {data['role']}")
    output(f"Status:   {data['status']}")
    output(f"Domains:  {data['domain_count']}")
    output(f"Created:  {data['created_at']}")


async def _find_user(session: AsyncSession, identifier: str) -> AppUser | None:
    raw = identifier.strip()
    if not raw:
        return None
    try:
        parsed_id = UUID(raw)
    except ValueError:
        parsed_id = None
    if parsed_id is not None:
        by_id = await session.get(AppUser, parsed_id)
        if by_id is not None:
            return by_id
    return (
        await session.execute(
            select(AppUser).where(AppUser.username_normalized == raw.casefold())
        )
    ).scalar_one_or_none()


async def _user_domain_count(session: AsyncSession, user_id: UUID) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(ManagedDomain)
        .where(
            ManagedDomain.user_id == user_id,
            ManagedDomain.deleted_at.is_(None),
        )
    )
    return int(count or 0)


async def _active_admin_count(session: AsyncSession) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(AppUser)
        .where(
            AppUser.role == "admin",
            AppUser.is_active.is_(True),
            AppUser.banned_at.is_(None),
        )
    )
    return int(count or 0)


def _resolve_password(args: argparse.Namespace, err: OutputFn) -> str | None:
    if args.password is not None:
        return str(args.password)
    if args.prompt_password:
        first = getpass.getpass("New password: ")
        second = getpass.getpass("Confirm password: ")
        if first != second:
            err("Passwords do not match.")
            return None
        return first
    err("Provide either --password or --prompt-password.")
    return None


async def _with_ready_session(
    settings: Settings,
    err: OutputFn,
    handler: Callable[[AsyncSession], asyncio.Future | object],
) -> int:
    resources = create_resources(settings)
    try:
        if not await resources.database_ready():
            err(
                "Database is not ready or migrations are pending. "
                "Run domainsmanager-migrate first."
            )
            return 1
        async with resources.sessions() as session:
            return int(await handler(session))  # type: ignore[misc]
    finally:
        await resources.close()


async def _run_escape_login(
    settings: Settings,
    args: argparse.Namespace,
    output: OutputFn,
    err: OutputFn,
) -> int:
    async def handle(session: AsyncSession) -> int:
        token, row = await create_one_time_escape(session)
        site_url_row = await session.get(GlobalSetting, "site_url")
        site_url = site_url_row.value if site_url_row is not None else None
        path = build_escape_path(token)
        url = build_escape_url(token, site_url)
        expires_at = row.expires_at.isoformat() if row.expires_at is not None else None
        if args.as_json:
            output(
                json.dumps(
                    {
                        "event": "anti_bot_escape_created",
                        "kind": row.kind,
                        "path": path,
                        "url": url,
                        "expires_at": expires_at,
                    },
                    separators=(",", ":"),
                )
            )
        else:
            output(
                "已生成一次性应急逃生登录入口（15 分钟有效，不限登录用户，单次登录成功后失效）："
            )
            if url:
                output(f"URL:        {url}")
            output(f"Path:       {path}")
            if expires_at:
                output(f"Expires At: {expires_at}")
        return 0

    return await _with_ready_session(settings, err, handle)


async def _run_user_list(
    settings: Settings,
    args: argparse.Namespace,
    output: OutputFn,
    err: OutputFn,
) -> int:
    async def handle(session: AsyncSession) -> int:
        filters = []
        if args.query:
            pattern = f"%{args.query}%"
            filters.append(
                AppUser.username.ilike(pattern) | AppUser.email.ilike(pattern)
            )
        if args.role:
            filters.append(AppUser.role == args.role)
        if args.status == "active":
            filters.extend([AppUser.is_active.is_(True), AppUser.banned_at.is_(None)])
        elif args.status == "banned":
            filters.append(
                AppUser.banned_at.is_not(None) | AppUser.is_active.is_(False)
            )
        rows = (
            await session.execute(
                select(AppUser, func.count(ManagedDomain.id))
                .outerjoin(
                    ManagedDomain,
                    (ManagedDomain.user_id == AppUser.id)
                    & ManagedDomain.deleted_at.is_(None),
                )
                .where(*filters)
                .group_by(AppUser.id)
                .order_by(AppUser.username_normalized.asc(), AppUser.id.asc())
            )
        ).all()
        items = [_serialize_user(user, int(count)) for user, count in rows]
        if args.as_json:
            output(
                json.dumps({"items": items, "total": len(items)}, separators=(",", ":"))
            )
            return 0
        if not items:
            output("No users matched.")
            return 0
        for item in items:
            output(
                f"{item['username']}  role={item['role']}  status={item['status']}  "
                f"email={item['email'] or '-'}  domains={item['domain_count']}  id={item['id']}"
            )
        return 0

    return await _with_ready_session(settings, err, handle)


async def _run_user_get(
    settings: Settings,
    args: argparse.Namespace,
    output: OutputFn,
    err: OutputFn,
) -> int:
    async def handle(session: AsyncSession) -> int:
        user = await _find_user(session, args.identifier)
        if user is None:
            err(f"User not found: {args.identifier}")
            return 1
        data = _serialize_user(user, await _user_domain_count(session, user.id))
        _emit_user(data, as_json=bool(args.as_json), output=output)
        return 0

    return await _with_ready_session(settings, err, handle)


_EMAIL_ADAPTER = TypeAdapter(EmailStr)


def _validate_cli_email(raw: str | None) -> str | None:
    """使用与 API Schema 一致的 EmailStr 校验 CLI 传入邮箱，防止非法值落库导致接口序列化 500。"""
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    return str(_EMAIL_ADAPTER.validate_python(stripped))


async def _run_user_create(
    settings: Settings,
    args: argparse.Namespace,
    output: OutputFn,
    err: OutputFn,
) -> int:
    password = _resolve_password(args, err)
    if password is None:
        return 2
    try:
        display_username, normalized = normalize_username(args.username)
        validate_password(password)
        validated_email = _validate_cli_email(args.email)
    except (InvalidUsernameError, InvalidPasswordError) as error:
        err(str(error))
        return 2
    except ValidationError:
        err(f"Invalid email address: {args.email}")
        return 2

    async def handle(session: AsyncSession) -> int:
        existing = await session.scalar(
            select(AppUser.id).where(AppUser.username_normalized == normalized)
        )
        if existing is not None:
            err(f"Username already exists: {display_username}")
            return 1
        now = datetime.now(UTC)
        user_id = uuid4()
        password_hash = await asyncio.to_thread(PasswordService().hash, password)
        user = AppUser(
            id=user_id,
            username=display_username,
            username_normalized=normalized,
            password_hash=password_hash,
            email=validated_email,
            pending_email=None,
            email_verified_at=None,
            role=args.role,
            preferences={},
            is_active=True,
            banned_at=None,
            password_changed_at=now,
            last_login_at=None,
            created_at=now,
            updated_at=now,
        )
        session.add(user)
        session.add(
            SecurityAuditEvent(
                id=uuid4(),
                actor_user_id=None,
                event_type="cli.user_created",
                target_type="user",
                target_id=user_id,
                event_metadata={"username": display_username, "role": args.role},
                occurred_at=now,
            )
        )
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            err(f"Username already exists: {display_username}")
            return 1
        _emit_user(_serialize_user(user, 0), as_json=bool(args.as_json), output=output)
        return 0

    return await _with_ready_session(settings, err, handle)


async def _run_user_set_role(
    settings: Settings,
    args: argparse.Namespace,
    output: OutputFn,
    err: OutputFn,
) -> int:
    async def handle(session: AsyncSession) -> int:
        user = await _find_user(session, args.identifier)
        if user is None:
            err(f"User not found: {args.identifier}")
            return 1
        old_role = user.role
        if old_role != args.role:
            if (
                old_role == "admin"
                and args.role != "admin"
                and user.is_active
                and user.banned_at is None
                and await _active_admin_count(session) <= 1
            ):
                err("Cannot demote the last active administrator.")
                return 1
            now = datetime.now(UTC)
            user.role = args.role
            user.updated_at = now
            session.add(
                SecurityAuditEvent(
                    id=uuid4(),
                    actor_user_id=None,
                    event_type="cli.user_role_updated",
                    target_type="user",
                    target_id=user.id,
                    event_metadata={"old_role": old_role, "new_role": args.role},
                    occurred_at=now,
                )
            )
            await session.commit()
        data = _serialize_user(user, await _user_domain_count(session, user.id))
        _emit_user(data, as_json=bool(args.as_json), output=output)
        return 0

    return await _with_ready_session(settings, err, handle)


async def _run_user_reset_password(
    settings: Settings,
    args: argparse.Namespace,
    output: OutputFn,
    err: OutputFn,
) -> int:
    password = _resolve_password(args, err)
    if password is None:
        return 2
    try:
        validate_password(password)
    except InvalidPasswordError as error:
        err(str(error))
        return 2

    async def handle(session: AsyncSession) -> int:
        user = await _find_user(session, args.identifier)
        if user is None:
            err(f"User not found: {args.identifier}")
            return 1
        now = datetime.now(UTC)
        user.password_hash = await asyncio.to_thread(PasswordService().hash, password)
        user.password_changed_at = now
        user.updated_at = now
        session_ids = select(AuthSession.id).where(AuthSession.user_id == user.id)
        await session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=now, revoke_reason="cli_password_reset")
        )
        await session.execute(
            update(AuthRefreshToken)
            .where(
                AuthRefreshToken.session_id.in_(session_ids),
                AuthRefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        session.add(
            SecurityAuditEvent(
                id=uuid4(),
                actor_user_id=None,
                event_type="cli.user_password_reset",
                target_type="user",
                target_id=user.id,
                event_metadata={"username": user.username},
                occurred_at=now,
            )
        )
        await session.commit()
        if args.as_json:
            output(
                json.dumps(
                    {
                        "event": "user_password_reset",
                        "user_id": str(user.id),
                        "username": user.username,
                    },
                    separators=(",", ":"),
                )
            )
        else:
            output(
                f"Password reset for {user.username} ({user.id}); all active sessions revoked."
            )
        return 0

    return await _with_ready_session(settings, err, handle)


async def _run_user_delete(
    settings: Settings,
    args: argparse.Namespace,
    output: OutputFn,
    err: OutputFn,
) -> int:
    async def handle(session: AsyncSession) -> int:
        user = await _find_user(session, args.identifier)
        if user is None:
            err(f"User not found: {args.identifier}")
            return 1
        if (
            user.role == "admin"
            and user.is_active
            and user.banned_at is None
            and await _active_admin_count(session) <= 1
        ):
            err("Cannot delete the last active administrator.")
            return 1
        if not args.yes:
            if not sys.stdin.isatty():
                err("Refusing to delete user without --yes in non-interactive mode.")
                return 2
            confirm = input(
                f"Delete user '{user.username}' ({user.id}) and all owned data? [y/N]: "
            )
            if confirm.strip().lower() not in {"y", "yes"}:
                output("Aborted.")
                return 1
        now = datetime.now(UTC)
        user_id = user.id
        username = user.username
        # 保留历史安全审计记录，仅将关联的 actor_user_id 置空，避免删号时审计轨迹丢失。
        await session.execute(
            update(SecurityAuditEvent)
            .where(SecurityAuditEvent.actor_user_id == user_id)
            .values(actor_user_id=None)
        )
        await session.delete(user)
        session.add(
            SecurityAuditEvent(
                id=uuid4(),
                actor_user_id=None,
                event_type="cli.user_deleted",
                target_type="user",
                target_id=user_id,
                event_metadata={"username": username},
                occurred_at=now,
            )
        )
        await session.commit()
        if args.as_json:
            output(
                json.dumps(
                    {
                        "event": "user_deleted",
                        "user_id": str(user_id),
                        "username": username,
                    },
                    separators=(",", ":"),
                )
            )
        else:
            output(f"Deleted user {username} ({user_id}).")
        return 0

    return await _with_ready_session(settings, err, handle)


def _add_json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )


def _add_password_flags(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--password",
        help="Password value (prefer --prompt-password on shared terminals).",
    )
    group.add_argument(
        "--prompt-password",
        action="store_true",
        help="Prompt interactively for the password without echoing.",
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="appctl",
        description="DomainsManager operational control CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    escape_parser = subparsers.add_parser(
        "escape-login",
        help="Generate a 15-minute one-time anti-bot escape login link.",
    )
    _add_json_flag(escape_parser)
    escape_parser.set_defaults(handler=_run_escape_login)

    user_parser = subparsers.add_parser(
        "user",
        help="Manage users, roles, and passwords.",
    )
    user_sub = user_parser.add_subparsers(dest="user_command", required=True)

    list_parser = user_sub.add_parser("list", help="List users.")
    list_parser.add_argument("--query", help="Filter by username or email.")
    list_parser.add_argument("--role", choices=("user", "admin"))
    list_parser.add_argument("--status", choices=("active", "banned"))
    _add_json_flag(list_parser)
    list_parser.set_defaults(handler=_run_user_list)

    get_parser = user_sub.add_parser("get", help="Show details for a user.")
    get_parser.add_argument("identifier", help="Username or user UUID.")
    _add_json_flag(get_parser)
    get_parser.set_defaults(handler=_run_user_get)

    create_parser = user_sub.add_parser("create", help="Create a new user.")
    create_parser.add_argument("username", help="Username (3-128 ASCII chars).")
    _add_password_flags(create_parser)
    create_parser.add_argument("--email", help="Optional email address.")
    create_parser.add_argument(
        "--role", choices=("user", "admin"), default="user", help="Account role."
    )
    _add_json_flag(create_parser)
    create_parser.set_defaults(handler=_run_user_create)

    role_parser = user_sub.add_parser("set-role", help="Update a user's role.")
    role_parser.add_argument("identifier", help="Username or user UUID.")
    role_parser.add_argument("role", choices=("user", "admin"))
    _add_json_flag(role_parser)
    role_parser.set_defaults(handler=_run_user_set_role)

    reset_parser = user_sub.add_parser(
        "reset-password", help="Reset a user's password and revoke all sessions."
    )
    reset_parser.add_argument("identifier", help="Username or user UUID.")
    _add_password_flags(reset_parser)
    _add_json_flag(reset_parser)
    reset_parser.set_defaults(handler=_run_user_reset_password)

    delete_parser = user_sub.add_parser(
        "delete", help="Delete a user and cascade owned records."
    )
    delete_parser.add_argument("identifier", help="Username or user UUID.")
    delete_parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip interactive confirmation.",
    )
    _add_json_flag(delete_parser)
    delete_parser.set_defaults(handler=_run_user_delete)

    return parser


async def run(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    output: OutputFn = print,
    error_output: OutputFn | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    effective_settings = settings or get_settings()
    err = error_output or (lambda msg: print(msg, file=sys.stderr))
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.error(f"unknown command: {args.command}")
        return 2
    return int(await handler(effective_settings, args, output, err))


def main(argv: Sequence[str] | None = None) -> None:
    raise SystemExit(asyncio.run(run(argv)))


if __name__ == "__main__":
    main()
