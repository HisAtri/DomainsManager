from __future__ import annotations

import hashlib
import logging
import smtplib
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_api.anti_bot import (
    verify as verify_anti_bot,
)
from domainsmanager_api.anti_bot import (
    verify_image_captcha,
)
from domainsmanager_api.dependencies import (
    AuthContextDependency,
    AuthServiceDependency,
    CurrentUserDependency,
    ResourcesDependency,
    RuntimeSettingsDependency,
    get_session,
)
from domainsmanager_api.email_verification import begin as begin_email_verification
from domainsmanager_api.email_verification import confirm as confirm_email_verification
from domainsmanager_api.email_verification import (
    finalize_challenge as finalize_email_verification,
)
from domainsmanager_api.email_verification import (
    prepare as prepare_email_verification,
)
from domainsmanager_api.email_verification import (
    record_pending_email,
    setting_values,
    validate_allowlist,
    validate_site_url,
)
from domainsmanager_api.email_verification import (
    release_challenge as release_email_verification,
)
from domainsmanager_api.email_verification import (
    reserve_challenge as reserve_email_verification,
)
from domainsmanager_api.notifier import send_verification_email
from domainsmanager_api.pow import verify_pow
from domainsmanager_api.rate_limit import (
    enforce_anonymous_ip_rate_limit,
    enforce_subject_rate_limit,
)
from domainsmanager_api.schemas.auth import (
    AuthResultResponse,
    ChangePasswordRequest,
    EmailVerificationConfirmRequest,
    EmailVerificationResponse,
    RegisterRequest,
    TokenPairResponse,
    UpdateCurrentUserRequest,
    UserResponse,
    UserSettings,
    UserSettingsPatch,
)
from domainsmanager_application.auth import UserRecord
from domainsmanager_application.notifications import NotificationDeliverySuppressed
from domainsmanager_application.security import (
    InvalidPasswordError,
    InvalidUsernameError,
)
from domainsmanager_application.services import (
    AccountBannedError,
    AuthenticationError,
    AuthenticationResult,
    InvalidTokenError,
    PasswordMismatchError,
    PasswordReusedError,
    RegistrationDisabledError,
    TokenPair,
    UsernameTakenError,
)
from domainsmanager_persistence.models import AppUser, GlobalSetting, SecurityAuditEvent

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["Authentication"])
# 无匿名 IP 限流且关闭全局反机器人时，单个用户连续登录失败超过 5 次自动触发图形验证码保护。
_AUTO_LOGIN_CAPTCHA_FAILURE_THRESHOLD = 5
_AUTO_LOGIN_CAPTCHA_TTL_SECONDS = 1800

AUTH_ERRORS = (
    RegistrationDisabledError,
    UsernameTakenError,
    PasswordReusedError,
    AccountBannedError,
    AuthenticationError,
    InvalidTokenError,
    PasswordMismatchError,
    InvalidUsernameError,
    InvalidPasswordError,
)


def no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"


def user_response(user: UserRecord) -> UserResponse:
    return UserResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        pending_email=user.pending_email,
        email_verified_at=user.email_verified_at,
        password_auth_enabled=user.password_auth_enabled,
        username_setup_required=user.username_setup_required,
        role=user.role,
        status="banned"
        if user.banned_at is not None or not user.is_active
        else "active",
        last_login_at=user.last_login_at,
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


def token_response(tokens: TokenPair) -> TokenPairResponse:
    return TokenPairResponse(
        access_token=tokens.access_token,
        token_type="bearer",
        expires_in=tokens.expires_in,
    )


def auth_response(result: AuthenticationResult) -> AuthResultResponse:
    return AuthResultResponse(
        user=user_response(result.user),
        tokens=token_response(result.tokens),
    )


def set_refresh_cookie(response: Response, token: str, request: Request) -> None:
    settings = request.app.state.settings
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=token,
        max_age=settings.refresh_token_ttl_seconds,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        path=f"{settings.api_prefix}/auth",
    )


def clear_refresh_cookie(response: Response, request: Request) -> None:
    settings = request.app.state.settings
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        path=f"{settings.api_prefix}/auth",
    )


def raise_auth_error(error: Exception) -> None:
    if isinstance(error, RegistrationDisabledError):
        status_code = 403
    elif isinstance(error, (UsernameTakenError, PasswordReusedError)):
        status_code = 409
    elif isinstance(error, AccountBannedError):
        status_code = 403
    elif isinstance(error, (AuthenticationError, InvalidTokenError)):
        status_code = 401
    elif isinstance(
        error, (PasswordMismatchError, InvalidUsernameError, InvalidPasswordError)
    ):
        status_code = 422
    else:
        raise error
    headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
    raise HTTPException(
        status_code=status_code,
        detail={
            "code": getattr(error, "code", "validation_error"),
            "message": str(error),
        },
        headers=headers,
    ) from error


@router.post(
    "/register",
    response_model=AuthResultResponse,
    status_code=status.HTTP_201_CREATED,
    operation_id="registerUser",
)
async def register(
    body: RegisterRequest,
    request: Request,
    response: Response,
    auth: AuthServiceDependency,
    context: AuthContextDependency,
    anti_bot_session: Annotated[AsyncSession, Depends(get_session)],
) -> AuthResultResponse:
    # 若管理员开启匿名 IP 限流，须在调用 Turnstile/验证逻辑前拦截，防止以服务器为跳板放大验证请求。
    await enforce_anonymous_ip_rate_limit(request, "auth:register:ip", "expensive")
    await verify_anti_bot(
        request,
        anti_bot_session,
        "register",
        captcha_token=body.captcha_token,
        captcha_answer=body.captcha_answer,
        turnstile_token=body.turnstile_token,
    )
    config = await setting_values(anti_bot_session, request.app.state.settings)
    verification_enabled = bool(config["email_verification_enabled"])
    # 只要管理员配置了邮箱域名白名单，无论是否开启邮箱验证，注册时提交邮箱均须满足白名单约束。
    if body.email is not None:
        validate_allowlist(str(body.email), str(config["email_domain_allowlist"]))
    site_url: str | None = None
    if verification_enabled:
        # 开启邮箱验证时必须在建号之前完成必填与站点地址校验，防止绕过验证提前落库建号。
        if body.email is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "email_verification_required",
                    "message": "email is required when verification is enabled",
                },
            )
        try:
            site_url = validate_site_url(str(config["site_url"]))
        except ValueError as error:
            # 邮箱验证配置异常属于服务端内部细节，统一返回脱敏提示，避免把 Python 异常原文暴露到前端。
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "email_verification_configuration_error",
                    "message": "email verification is currently unavailable",
                },
            ) from error
    try:
        # 开启邮箱验证时，账号创建阶段暂不写入正式 email，交由 begin_email_verification 写入 pending_email，
        # 直至用户确认验证链接后才晋升为已验证邮箱。
        initial_email = (
            None
            if verification_enabled
            else (str(body.email) if body.email is not None else None)
        )
        result = await auth.register(
            body.username,
            body.password,
            initial_email,
            context,
        )
    except AUTH_ERRORS as error:
        raise_auth_error(error)
    if verification_enabled and body.email is not None and site_url is not None:
        session_factory = request.app.state.resources.sessions
        token, link = prepare_email_verification(site_url)
        async with session_factory() as session:
            try:
                await send_verification_email(str(body.email), link, session_factory)
            except (
                ValueError,
                NotificationDeliverySuppressed,
                smtplib.SMTPException,
                OSError,
                TimeoutError,
            ) as error:
                # 账号已独立提交，若此时返回 500 会导致用户重试注册触发 409 用户名冲突；
                # 因此降级为仅记录 pending_email（不消耗重发冷却）并正常返回登录态，引导用户稍后重发。
                logger.warning(
                    "Failed to send verification email during registration for user %s: %s",
                    result.user.id,
                    error,
                )
                await record_pending_email(
                    session, user_id=result.user.id, email=str(body.email)
                )
            else:
                await begin_email_verification(
                    session,
                    user_id=result.user.id,
                    email=str(body.email),
                    site_url=site_url,
                    token=token,
                )
            result = AuthenticationResult(
                user=await auth.get_user(result.user.id), tokens=result.tokens
            )
    no_store(response)
    response.headers["Location"] = str(request.url_for("getCurrentUser"))
    set_refresh_cookie(response, result.tokens.refresh_token, request)
    return auth_response(result)


@router.post(
    "/login",
    response_model=AuthResultResponse,
    operation_id="login",
)
async def login(
    request: Request,
    response: Response,
    auth: AuthServiceDependency,
    context: AuthContextDependency,
    session: Annotated[AsyncSession, Depends(get_session)],
    username: str = Form(min_length=1, max_length=320),
    password: str = Form(min_length=1, max_length=256),
    scope: str = Form(default=""),
    captcha_token: str | None = Form(default=None, max_length=2048),
    captcha_answer: str | None = Form(default=None, max_length=32),
    turnstile_token: str | None = Form(default=None, max_length=4096),
    escape_token: str | None = Form(default=None, max_length=256),
) -> AuthResultResponse:
    del scope
    # 开启匿名 IP 限流时优先按 X-Real-IP 拦截随机撞库与伪造验证令牌转发；默认仍按规范化用户名隔离限流。
    await enforce_anonymous_ip_rate_limit(request, "auth:login:ip", "expensive")
    user_key = hashlib.sha256(username.strip().casefold().encode("utf-8")).hexdigest()[
        :32
    ]
    await enforce_subject_rate_limit(
        request, f"auth:login:user:{user_key}", "expensive"
    )
    policies = await request.app.state.resources.ensure_fresh_policies()
    rate_limiter = request.app.state.resources.rate_limiter
    auto_captcha_eligible = (
        policies.anti_bot_mode == "disabled"
        and not policies.anonymous_ip_rate_limit_enabled
    )
    escape_row = None
    if escape_token is not None and escape_token.strip():
        from domainsmanager_api.anti_bot_escape import (
            finalize_escape_login,
            validate_escape_login,
        )

        escape_row = await validate_escape_login(
            session, token=escape_token, username=username
        )
        if escape_row is None:
            session.add(
                SecurityAuditEvent(
                    id=uuid4(),
                    actor_user_id=None,
                    event_type="auth.escape_login_failed",
                    target_type="user",
                    request_id=context.request_id,
                    ip_hash=context.ip_hash,
                    event_metadata={
                        "username_normalized": username.strip().casefold()[:128]
                    },
                    occurred_at=datetime.now(UTC),
                )
            )
            await session.commit()
            # 逃生令牌无效、已过期、已消费或与绑定管理员不匹配时统一返回通用校验失败，避免泄露绑定账号。
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "anti_bot_verification_failed",
                    "message": "anti-bot verification failed",
                },
            )
    else:
        if auto_captcha_eligible and (
            await rate_limiter.get_counter("login_failures", user_key)
            > _AUTO_LOGIN_CAPTCHA_FAILURE_THRESHOLD
        ):
            # 连续失败超过阈值后强制要求图形验证码；未携带时返回独立错误码引导前端即时弹出验证码。
            await verify_pow(request, session, "login")
            if not (captcha_token and captcha_token.strip()) or not (
                captcha_answer and captcha_answer.strip()
            ):
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "captcha_required",
                        "message": "captcha verification is required",
                    },
                    headers={"X-Captcha-Required": "true"},
                )
            await verify_image_captcha(
                request,
                "login",
                captcha_token=captcha_token,
                captcha_answer=captcha_answer,
            )
        else:
            await verify_anti_bot(
                request,
                session,
                "login",
                captcha_token=captcha_token,
                captcha_answer=captcha_answer,
                turnstile_token=turnstile_token,
            )
    try:
        result = await auth.login(username, password, context)
    except AUTH_ERRORS as error:
        session.add(
            SecurityAuditEvent(
                id=uuid4(),
                actor_user_id=None,
                event_type="auth.login_failed",
                target_type="user",
                request_id=context.request_id,
                ip_hash=context.ip_hash,
                event_metadata={
                    "reason": getattr(error, "code", "validation_error"),
                    "username_normalized": username.strip().casefold()[:128],
                },
                occurred_at=datetime.now(UTC),
            )
        )
        await session.commit()
        captcha_required = False
        if auto_captcha_eligible:
            failure_count = await rate_limiter.increment_counter(
                "login_failures", user_key, _AUTO_LOGIN_CAPTCHA_TTL_SECONDS
            )
            captcha_required = failure_count > _AUTO_LOGIN_CAPTCHA_FAILURE_THRESHOLD
        try:
            raise_auth_error(error)
        except HTTPException as exc:
            if captcha_required:
                headers = dict(exc.headers or {})
                headers["X-Captcha-Required"] = "true"
                raise HTTPException(
                    status_code=exc.status_code,
                    detail=exc.detail,
                    headers=headers,
                ) from exc
            raise
    await rate_limiter.reset_counter("login_failures", user_key)
    if escape_row is not None:
        from domainsmanager_api.anti_bot_escape import finalize_escape_login

        consumed = await finalize_escape_login(
            session,
            token_id=escape_row.id,
            token_kind=escape_row.kind,
            user_id=result.user.id,
            request_id=context.request_id,
        )
        if not consumed:
            await auth.logout(result.tokens.refresh_token, context)
            session.add(
                SecurityAuditEvent(
                    id=uuid4(),
                    actor_user_id=result.user.id,
                    event_type="auth.escape_login_failed",
                    target_type="user",
                    target_id=result.user.id,
                    request_id=context.request_id,
                    ip_hash=context.ip_hash,
                    event_metadata={"reason": "token_unavailable"},
                    occurred_at=datetime.now(UTC),
                )
            )
            await session.commit()
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "anti_bot_verification_failed",
                    "message": "anti-bot verification failed",
                },
            )
    no_store(response)
    set_refresh_cookie(response, result.tokens.refresh_token, request)
    return auth_response(result)


def _parse_origin(value: str | None) -> tuple[str, str] | None:
    if not value:
        return None
    parsed = urlsplit(value.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    return parsed.scheme.lower(), parsed.netloc.lower()


async def _verify_cookie_csrf_origin(request: Request, session: AsyncSession) -> None:
    """对依赖 Refresh Cookie 的状态变更接口执行同源 Origin/Referer 校验。

    非浏览器客户端通常不携带 Origin/Referer，予以放行；
    一旦浏览器携带跨站来源则拒绝，防止 SameSite=None 或同根子域场景下的登出/轮换 CSRF。
    """
    raw_origin = request.headers.get("origin")
    raw_referer = request.headers.get("referer")
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    request_host = (request.headers.get("host") or "").strip().lower()
    candidate = raw_origin if raw_origin is not None else raw_referer
    if not candidate:
        return
    parsed = _parse_origin(candidate)
    if parsed is None:
        logger.warning(
            "Rejected cookie-authenticated request with invalid origin: path=%s origin=%r referer=%r host=%r sec_fetch_site=%r",
            request.url.path,
            raw_origin,
            raw_referer,
            request_host,
            sec_fetch_site,
        )
        raise HTTPException(
            status_code=403,
            detail={
                "code": "csrf_origin_mismatch",
                "message": "cross-site request origin is not allowed",
            },
        )
    # Sec-Fetch-Site 由浏览器内核强制维护且无法跨站伪造，放行 same-origin 可避免开发代理或反代改写 Host 时误杀正常刷新/登出；
    # cross-site 与 same-site 仍须走下方显式白名单校验。
    if sec_fetch_site == "same-origin":
        return
    origin_scheme, origin_host = parsed
    allowed_origins: set[tuple[str, str]] = set()
    for configured in request.app.state.settings.cors_origins:
        normalized = _parse_origin(configured)
        if normalized is not None:
            allowed_origins.add(normalized)
    site_url_value = await session.scalar(
        select(GlobalSetting.value).where(GlobalSetting.key == "site_url")
    )
    site_origin = _parse_origin(site_url_value)
    if site_origin is not None:
        allowed_origins.add(site_origin)
    if (origin_scheme, origin_host) in allowed_origins:
        return
    if request_host and origin_host == request_host:
        return
    logger.warning(
        "Rejected cookie-authenticated request due to CSRF origin mismatch: path=%s origin=%r referer=%r host=%r sec_fetch_site=%r",
        request.url.path,
        raw_origin,
        raw_referer,
        request_host,
        sec_fetch_site,
    )
    raise HTTPException(
        status_code=403,
        detail={
            "code": "csrf_origin_mismatch",
            "message": "cross-site request origin is not allowed",
        },
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="logout",
)
async def logout(
    request: Request,
    response: Response,
    auth: AuthServiceDependency,
    context: AuthContextDependency,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    await _verify_cookie_csrf_origin(request, session)
    token = request.cookies.get(request.app.state.settings.refresh_cookie_name)
    if token is not None:
        await auth.logout(token, context)
    clear_refresh_cookie(response, request)


@router.post(
    "/token/refresh",
    response_model=TokenPairResponse,
    operation_id="refreshToken",
)
async def refresh_token(
    request: Request,
    response: Response,
    auth: AuthServiceDependency,
    context: AuthContextDependency,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TokenPairResponse:
    await _verify_cookie_csrf_origin(request, session)
    await enforce_anonymous_ip_rate_limit(request, "auth:refresh:ip", "normal")
    token = request.cookies.get(request.app.state.settings.refresh_cookie_name)
    if token is None:
        raise_auth_error(InvalidTokenError("refresh token is required"))
    # 刷新接口按令牌摘要限流，避免共享反代/CDN 边缘节点 IP 的不同用户互相触发 429。
    token_key = hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]
    await enforce_subject_rate_limit(
        request, f"auth:refresh:token:{token_key}", "normal"
    )
    try:
        tokens = await auth.rotate_refresh_token(token, context)
    except AUTH_ERRORS as error:
        raise_auth_error(error)
    no_store(response)
    set_refresh_cookie(response, tokens.refresh_token, request)
    return token_response(tokens)


@router.get(
    "/me",
    response_model=UserResponse,
    operation_id="getCurrentUser",
    name="getCurrentUser",
    tags=["Current user"],
)
async def get_me(current: CurrentUserDependency) -> UserResponse:
    return user_response(current.user)


@router.patch(
    "/me",
    response_model=UserResponse,
    operation_id="updateCurrentUser",
    tags=["Current user"],
)
async def update_me(
    http_request: Request,
    request: UpdateCurrentUserRequest,
    current: CurrentUserDependency,
    auth: AuthServiceDependency,
    context: AuthContextDependency,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: RuntimeSettingsDependency,
    resources: ResourcesDependency,
) -> UserResponse:
    if "email" not in request.model_fields_set:
        raise HTTPException(
            status_code=422,
            detail={"code": "validation_error", "message": "email is required"},
        )
    config = await setting_values(session, settings)
    if request.email is not None:
        validate_allowlist(str(request.email), str(config["email_domain_allowlist"]))
    if bool(config["email_verification_enabled"]) and request.email is not None:
        # 防止通过 PATCH /auth/me 绕过重发冷却与严格限流反复触发验证邮件中继。
        await enforce_subject_rate_limit(
            http_request, f"user:{current.user.id}:email_verify", "expensive"
        )
        try:
            site_url = validate_site_url(str(config["site_url"]))
            token, link = prepare_email_verification(site_url)
        except ValueError as error:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "email_verification_configuration_error",
                    "message": "email verification is currently unavailable",
                },
            ) from error
        # 先在数据库原子预占冷却与挑战记录再执行外部 SMTP I/O，阻断并发请求同时穿透 60 秒冷却。
        challenge_id = await reserve_email_verification(
            session,
            user_id=current.user.id,
            email=str(request.email),
            token=token,
        )
        if challenge_id is None:
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "email_verification_resend_cooldown",
                    "message": "please wait before requesting another verification email",
                },
                headers={"Retry-After": "60"},
            )
        try:
            await send_verification_email(str(request.email), link, resources.sessions)
        except (ValueError, NotificationDeliverySuppressed) as error:
            await release_email_verification(session, challenge_id=challenge_id)
            # 邮箱验证配置异常属于服务端内部细节，统一返回脱敏提示，避免把 Python 异常原文暴露到前端。
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "email_verification_configuration_error",
                    "message": "email verification is currently unavailable",
                },
            ) from error
        except (smtplib.SMTPException, OSError, TimeoutError) as error:
            await release_email_verification(session, challenge_id=challenge_id)
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "email_verification_delivery_failed",
                    "message": "failed to send verification email, please try again later",
                },
            ) from error
        except Exception:
            await release_email_verification(session, challenge_id=challenge_id)
            raise
        await finalize_email_verification(
            session,
            user_id=current.user.id,
            email=str(request.email),
        )
        session.add(
            SecurityAuditEvent(
                id=uuid4(),
                actor_user_id=current.user.id,
                event_type="auth.email_verification_requested",
                target_type="user",
                target_id=current.user.id,
                request_id=context.request_id,
                ip_hash=context.ip_hash,
                event_metadata={"source": "profile_update"},
                occurred_at=datetime.now(UTC),
            )
        )
        await session.commit()
        return user_response(await auth.get_user(current.user.id))
    try:
        user = await auth.update_profile(
            current.user.id,
            str(request.email) if request.email is not None else None,
            context,
        )
    except AUTH_ERRORS as error:
        raise_auth_error(error)
    return user_response(user)


@router.post(
    "/email-verifications/confirm",
    response_model=EmailVerificationResponse,
    operation_id="confirmEmailVerification",
)
async def confirm_email(
    body: EmailVerificationConfirmRequest,
    request: Request,
    context: AuthContextDependency,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> EmailVerificationResponse:
    await enforce_anonymous_ip_rate_limit(request, "auth:email_confirm:ip", "expensive")
    user = await confirm_email_verification(session, body.token)
    session.add(
        SecurityAuditEvent(
            id=uuid4(),
            actor_user_id=user.id,
            event_type="auth.email_verified",
            target_type="user",
            target_id=user.id,
            request_id=context.request_id,
            ip_hash=context.ip_hash,
            occurred_at=datetime.now(UTC),
        )
    )
    await session.commit()
    return EmailVerificationResponse(status="verified", email=user.email)


@router.post(
    "/me/email-verifications/resend",
    response_model=EmailVerificationResponse,
    operation_id="resendEmailVerification",
)
async def resend_email_verification(
    http_request: Request,
    current: CurrentUserDependency,
    context: AuthContextDependency,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: RuntimeSettingsDependency,
    resources: ResourcesDependency,
) -> EmailVerificationResponse:
    # 与 PATCH /auth/me 共享同一严格限流桶，防止高频触发外发验证邮件。
    await enforce_subject_rate_limit(
        http_request, f"user:{current.user.id}:email_verify", "expensive"
    )
    user = await session.get(AppUser, current.user.id)
    if user is None or not user.pending_email:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "email_verification_not_pending",
                "message": "there is no pending email verification",
            },
        )
    pending_email = user.pending_email
    config = await setting_values(session, settings)
    if not bool(config["email_verification_enabled"]):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "email_verification_not_pending",
                "message": "email verification is disabled",
            },
        )
    validate_allowlist(pending_email, str(config["email_domain_allowlist"]))
    try:
        site_url = validate_site_url(str(config["site_url"]))
        token, link = prepare_email_verification(site_url)
    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "email_verification_configuration_error",
                "message": "email verification is currently unavailable",
            },
        ) from error
    challenge_id = await reserve_email_verification(
        session,
        user_id=user.id,
        email=pending_email,
        token=token,
    )
    if challenge_id is None:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "email_verification_resend_cooldown",
                "message": "please wait before requesting another verification email",
            },
            headers={"Retry-After": "60"},
        )
    try:
        await send_verification_email(pending_email, link, resources.sessions)
    except (ValueError, NotificationDeliverySuppressed) as error:
        await release_email_verification(session, challenge_id=challenge_id)
        # 邮箱验证配置异常属于服务端内部细节，统一返回脱敏提示，避免把 Python 异常原文暴露到前端。
        raise HTTPException(
            status_code=422,
            detail={
                "code": "email_verification_configuration_error",
                "message": "email verification is currently unavailable",
            },
        ) from error
    except (smtplib.SMTPException, OSError, TimeoutError) as error:
        await release_email_verification(session, challenge_id=challenge_id)
        raise HTTPException(
            status_code=503,
            detail={
                "code": "email_verification_delivery_failed",
                "message": "failed to send verification email, please try again later",
            },
        ) from error
    except Exception:
        await release_email_verification(session, challenge_id=challenge_id)
        raise
    # 重发流程不改写 pending_email，避免用户在 SMTP 发信期间并发完成邮箱确认后被反向覆盖回待验证状态。
    session.add(
        SecurityAuditEvent(
            id=uuid4(),
            actor_user_id=user.id,
            event_type="auth.email_verification_requested",
            target_type="user",
            target_id=user.id,
            request_id=context.request_id,
            ip_hash=context.ip_hash,
            event_metadata={"source": "resend"},
            occurred_at=datetime.now(UTC),
        )
    )
    await session.commit()
    return EmailVerificationResponse(status="pending", pending_email=pending_email)


@router.post(
    "/me/password",
    response_model=TokenPairResponse,
    operation_id="changePassword",
    tags=["Current user"],
)
async def change_password(
    http_request: Request,
    request: ChangePasswordRequest,
    response: Response,
    current: CurrentUserDependency,
    auth: AuthServiceDependency,
    context: AuthContextDependency,
) -> TokenPairResponse:
    # 改密接口需校验当前密码，套用 expensive 限流收紧暴力撞库窗口。
    await enforce_subject_rate_limit(
        http_request, f"user:{current.user.id}:change_password", "expensive"
    )
    try:
        tokens = await auth.change_password(
            current,
            request.current_password,
            request.new_password,
            context,
        )
    except AUTH_ERRORS as error:
        raise_auth_error(error)
    no_store(response)
    return token_response(tokens)


def _settings_from_preferences(preferences: dict[str, object]) -> UserSettings:
    # 历史版本曾允许保存 0 天；读取已落库偏好时过滤非正整数，避免老数据触发 500，同时写入仍由 UserSettingsPatch 严格拦截。
    normalized = dict(preferences)
    raw_days = normalized.get("expiration_warning_days")
    if isinstance(raw_days, list):
        normalized["expiration_warning_days"] = [
            item
            for item in raw_days
            if isinstance(item, int) and not isinstance(item, bool) and item > 0
        ]
    return UserSettings.model_validate(normalized)


@router.get(
    "/me/settings",
    response_model=UserSettings,
    operation_id="getCurrentUserSettings",
    tags=["Current user"],
)
async def get_settings(current: CurrentUserDependency) -> UserSettings:
    return _settings_from_preferences(current.user.preferences)


@router.patch(
    "/me/settings",
    response_model=UserSettings,
    operation_id="updateCurrentUserSettings",
    tags=["Current user"],
)
async def update_settings(
    request: UserSettingsPatch,
    current: CurrentUserDependency,
    auth: AuthServiceDependency,
    context: AuthContextDependency,
) -> UserSettings:
    if not request.model_fields_set:
        raise HTTPException(
            status_code=422,
            detail={"code": "validation_error", "message": "no settings supplied"},
        )
    supplied = request.model_dump(include=request.model_fields_set)
    if any(value is None for value in supplied.values()):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "validation_error",
                "message": "settings cannot be null",
            },
        )
    existing = _settings_from_preferences(current.user.preferences)
    updated = UserSettings.model_validate({**existing.model_dump(), **supplied})
    user = await auth.update_settings(
        current.user.id,
        updated.model_dump(),
        context,
    )
    return _settings_from_preferences(user.preferences)
