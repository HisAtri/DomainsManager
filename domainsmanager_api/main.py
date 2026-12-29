import logging
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response

from domainsmanager_api.anti_bot import router as anti_bot_router
from domainsmanager_api.api.admin import router as admin_router
from domainsmanager_api.api.auth import router as auth_router
from domainsmanager_api.api.domains import router as domains_router
from domainsmanager_api.api.health import router as health_router
from domainsmanager_api.api.notifications import router as notifications_router
from domainsmanager_api.api.oauth import router as oauth_router
from domainsmanager_api.api.site_config import router as site_config_router
from domainsmanager_api.api.tasks import router as tasks_router
from domainsmanager_api.errors import install_exception_handlers
from domainsmanager_api.frontend import FrontendApp
from domainsmanager_api.middleware import RequestIdMiddleware
from domainsmanager_api.pow import POW_HEADER_NAME
from domainsmanager_api.pow import router as pow_router
from domainsmanager_api.resources import Resources, create_resources
from domainsmanager_api.settings import Settings, get_settings

ResourceFactory = Callable[[Settings], Resources]
logger = logging.getLogger("domainsmanager.bootstrap")
_DEFAULT_SECRET_PLACEHOLDERS = frozenset({"replace-me", "change-me"})
_RECOMMENDED_SECRET_BYTES = 32


def _warn_weak_auth_secrets(settings: Settings) -> None:
    """启动时提示默认占位或过短的认证密钥，不阻断启动以兼容本地开发与已有部署。"""
    for env_name, secret in (
        ("DOMAINSMANAGER_JWT_SECRET_KEY", settings.jwt_secret_key),
        ("DOMAINSMANAGER_REFRESH_TOKEN_PEPPER", settings.refresh_token_pepper),
    ):
        if secret is None:
            continue
        raw = secret.get_secret_value()
        if raw.strip().lower() in _DEFAULT_SECRET_PLACEHOLDERS:
            logger.warning(
                "%s is using a default placeholder value; generate a strong random secret before production use.",
                env_name,
            )
        elif len(raw.encode("utf-8")) < _RECOMMENDED_SECRET_BYTES:
            logger.warning(
                "%s is shorter than %d bytes; consider using a longer random secret for production use.",
                env_name,
                _RECOMMENDED_SECRET_BYTES,
            )


def create_app(
    settings: Settings | None = None,
    *,
    resource_factory: ResourceFactory = create_resources,
    manage_resources: bool = True,
) -> FastAPI:
    effective_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        raw_workers = os.environ.get("DOMAINSMANAGER_WORKERS") or os.environ.get(
            "WEB_CONCURRENCY"
        )
        try:
            configured_workers = int(raw_workers) if raw_workers else 1
        except ValueError:
            configured_workers = 1
        # 即使绕过 cli.py 直接通过 uvicorn --workers 启动，也阻止多 Worker 缺失认证密钥或使用内存限流后端。
        if configured_workers > 1 and (
            effective_settings.jwt_secret_key is None
            or not effective_settings.jwt_secret_key.get_secret_value()
            or effective_settings.refresh_token_pepper is None
            or not effective_settings.refresh_token_pepper.get_secret_value()
        ):
            raise RuntimeError(
                "DOMAINSMANAGER_JWT_SECRET_KEY and DOMAINSMANAGER_REFRESH_TOKEN_PEPPER "
                "must be configured when running multiple API workers."
            )
        if configured_workers > 1 and effective_settings.rate_limit_backend == "memory":
            raise RuntimeError(
                "DOMAINSMANAGER_RATE_LIMIT_BACKEND=redis must be configured "
                "when running multiple API workers."
            )
        _warn_weak_auth_secrets(effective_settings)
        if effective_settings.refresh_cookie_samesite == "strict":
            logger.warning(
                "DOMAINSMANAGER_REFRESH_COOKIE_SAMESITE=strict prevents browsers from sending "
                "the refresh cookie on cross-site OAuth link callbacks; use 'lax' or 'none' if OAuth linking is enabled."
            )
        if effective_settings.migrate_on_startup:
            from domainsmanager_persistence.db import run_migrations

            await run_migrations(effective_settings.database_config())
        resources = resource_factory(effective_settings)
        app.state.resources = resources
        try:
            if isinstance(resources, Resources):
                if not await resources.database_ready():
                    logger.warning(
                        "Database schema is not at the latest Alembic revision; "
                        "run domainsmanager-migrate before serving traffic."
                    )
                await resources.rate_limiter.start()
                await resources.reload_global_policies()
            if (
                effective_settings.bootstrap_admin_username is not None
                and effective_settings.bootstrap_admin_password is not None
            ):
                await resources.auth.bootstrap_first_admin(
                    effective_settings.bootstrap_admin_username,
                    effective_settings.bootstrap_admin_password.get_secret_value(),
                )
            elif isinstance(resources, Resources):
                # 未配置初始管理员环境变量时，仅在空库首次启动自动生成默认 admin，
                # 并使用 WARNING 级别确保在未单独配置 root handler 时也能输出到控制台。
                created = await resources.auth.bootstrap_default_admin()
                if created is not None:
                    username, password = created
                    logger.warning(
                        "Initialized default admin account for empty database: "
                        "username=%s password=%s (shown once; please change this password after login)",
                        username,
                        password,
                    )
            yield
        finally:
            if manage_resources:
                await resources.close()

    app = FastAPI(
        title=effective_settings.app_name,
        version=effective_settings.app_version,
        docs_url="/docs" if effective_settings.docs_enabled else None,
        redoc_url="/redoc" if effective_settings.docs_enabled else None,
        openapi_url="/openapi.json" if effective_settings.docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = effective_settings
    if effective_settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=effective_settings.cors_origins,
            allow_credentials=True,
            # 管理端全局设置保存使用 PUT，管理端软删除域名需携带 X-Confirm-Action，PoW 统一使用 X-PoW-Payload 请求头。
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "If-Match",
                "X-Confirm-Action",
                POW_HEADER_NAME,
                "X-Request-ID",
            ],
            # 跨源部署时需显式暴露自定义响应头，确保前端能读取自动图形验证码触发标记、ETag 与请求追踪 ID。
            expose_headers=[
                "ETag",
                "X-Captcha-Required",
                "X-Request-ID",
            ],
        )
    app.add_middleware(
        RequestIdMiddleware,
        header_name=effective_settings.request_id_header,
    )
    install_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(auth_router, prefix=effective_settings.api_prefix)
    app.include_router(oauth_router, prefix=effective_settings.api_prefix)
    app.include_router(site_config_router, prefix=effective_settings.api_prefix)
    app.include_router(anti_bot_router, prefix=effective_settings.api_prefix)
    app.include_router(pow_router, prefix=effective_settings.api_prefix)
    app.include_router(admin_router, prefix=effective_settings.api_prefix)
    app.include_router(domains_router, prefix=effective_settings.api_prefix)
    app.include_router(tasks_router, prefix=effective_settings.api_prefix)
    app.include_router(notifications_router, prefix=effective_settings.api_prefix)
    frontend = FrontendApp(effective_settings.frontend_dist_path)

    @app.api_route(
        "/{path:path}",
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
    async def serve_frontend(request: Request, path: str) -> Response:
        return await frontend.handle(request, path)

    return app


app = create_app()
