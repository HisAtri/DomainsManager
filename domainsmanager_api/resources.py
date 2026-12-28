import asyncio
import logging
import secrets
from dataclasses import dataclass, field
from datetime import timedelta
from time import monotonic

from alembic.script import ScriptDirectory
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from domainsmanager_api.global_setting_registry import GLOBAL_SETTING_BY_KEY
from domainsmanager_api.notifier import deliver
from domainsmanager_api.oauth_providers import build_oauth_providers
from domainsmanager_api.pow import DeterministicPowPool
from domainsmanager_api.rate_limit import RateLimiter, create_rate_limiter
from domainsmanager_api.runtime_policies import RuntimePolicies
from domainsmanager_api.settings import Settings
from domainsmanager_application.domains import DomainService
from domainsmanager_application.notifications import (
    NotificationOutboxService,
    NotificationRuleService,
)
from domainsmanager_application.oauth import OAuthService
from domainsmanager_application.scheduler import DomainSchedulerService, SchedulerPolicy
from domainsmanager_application.security import (
    AccessTokenService,
    PasswordService,
    RefreshTokenService,
)
from domainsmanager_application.services import AuthConfiguration, AuthService
from domainsmanager_application.tasks import RefreshTaskService, TaskExecutionPolicy
from domainsmanager_lookup import DomainLookup
from domainsmanager_persistence import (
    SqlAlchemyLookupStore,
    create_engine,
    create_session_factory,
)
from domainsmanager_persistence.auth import SqlAlchemyUnitOfWorkFactory
from domainsmanager_persistence.db import create_alembic_config
from domainsmanager_persistence.models import GlobalSetting

logger = logging.getLogger(__name__)

_EPHEMERAL_SECRET_BYTES = 48


@dataclass(slots=True)
class Resources:
    settings: Settings
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    lookup: DomainLookup
    auth: AuthService
    domains: DomainService
    tasks: RefreshTaskService
    scheduler: DomainSchedulerService
    notifications: NotificationRuleService
    notifier: NotificationOutboxService
    rate_limiter: RateLimiter
    pow_pool: DeterministicPowPool
    policies: RuntimePolicies = field(default_factory=RuntimePolicies)
    oauth: OAuthService | None = None
    enable_pow_pool: bool = True
    _policies_checked_at: float = field(default=0.0, repr=False)
    _policies_fingerprint: tuple[int, int, str | None] | None = field(
        default=None, repr=False
    )
    _policies_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, init=False, repr=False
    )
    _expected_migration_heads: set[str] | None = field(
        default=None, init=False, repr=False
    )
    background_health: dict[str, bool] = field(
        default_factory=dict, init=False, repr=False
    )

    def background_ready(self) -> bool:
        """一体化模式下任一后台监督协程异常退出且尚未恢复时，向 /health/ready 报告未就绪。"""
        return all(self.background_health.values())

    async def _read_policies_fingerprint(self) -> tuple[int, int, str | None]:
        async with self.sessions() as session:
            count, version_sum, latest_updated = (
                await session.execute(
                    select(
                        func.count(),
                        func.coalesce(func.sum(GlobalSetting.version), 0),
                        func.max(GlobalSetting.updated_at),
                    )
                )
            ).one()
        return (
            int(count or 0),
            int(version_sum or 0),
            str(latest_updated) if latest_updated is not None else None,
        )

    async def ensure_fresh_policies(
        self, *, max_age_seconds: float = 5.0
    ) -> RuntimePolicies:
        """按短周期节流比对数据库版本摘要，兼顾单进程共享零重载与多进程 5 秒内同步。"""
        now = monotonic()
        if (
            self._policies_fingerprint is not None
            and now - self._policies_checked_at < max_age_seconds
        ):
            return self.policies
        async with self._policies_lock:
            # 拿锁后二次检查，防止一体机模式下多个后台协程在同一毫秒到期时重复查库。
            if (
                self._policies_fingerprint is not None
                and monotonic() - self._policies_checked_at < max_age_seconds
            ):
                return self.policies
            fingerprint = await self._read_policies_fingerprint()
            self._policies_checked_at = monotonic()
            if fingerprint != self._policies_fingerprint:
                return await self._reload_global_policies_locked()
            return self.policies

    async def reload_global_policies(self) -> RuntimePolicies:
        """Refresh runtime policies from persisted settings without restarting the process."""
        async with self._policies_lock:
            return await self._reload_global_policies_locked()

    async def _reload_global_policies_locked(self) -> RuntimePolicies:
        policy_fields = RuntimePolicies.model_fields
        keys = [
            key
            for key, definition in GLOBAL_SETTING_BY_KEY.items()
            if key in policy_fields
        ]
        async with self.sessions() as session:
            rows = {
                row.key: row.value
                for row in (
                    await session.execute(
                        select(GlobalSetting).where(GlobalSetting.key.in_(keys))
                    )
                ).scalars()
            }
            count, version_sum, latest_updated = (
                await session.execute(
                    select(
                        func.count(),
                        func.coalesce(func.sum(GlobalSetting.version), 0),
                        func.max(GlobalSetting.updated_at),
                    )
                )
            ).one()
        self._policies_fingerprint = (
            int(count or 0),
            int(version_sum or 0),
            str(latest_updated) if latest_updated is not None else None,
        )
        self._policies_checked_at = monotonic()
        default_policies = RuntimePolicies().model_dump()
        overrides: dict[str, object] = {}
        for key, raw in rows.items():
            definition = GLOBAL_SETTING_BY_KEY[key]
            if definition.kind == "boolean":
                overrides[key] = raw == "true"
            elif definition.kind == "integer":
                overrides[key] = int(raw)
            elif definition.kind == "number":
                overrides[key] = float(raw)
            elif definition.kind == "string":
                # 仅当策略模型中该字段默认为 None（如 smtp_host、webhook_proxy_url）时，
                # 才将空字符串归一化为 None；不可空 str 字段保留 ""，避免保存空值后触发 Pydantic 校验崩溃。
                overrides[key] = (
                    raw or None if default_policies.get(key) is None else raw
                )
            else:
                overrides[key] = raw or None
        effective = RuntimePolicies.model_validate({**default_policies, **overrides})
        self.policies = effective
        self.auth._configuration = AuthConfiguration(
            registration_enabled=effective.registration_enabled,
            access_ttl=timedelta(seconds=self.settings.access_token_ttl_seconds),
            refresh_ttl=timedelta(seconds=self.settings.refresh_token_ttl_seconds),
        )
        self.domains._initial_task_max_attempts = effective.task_max_attempts
        self.tasks._policy = TaskExecutionPolicy(
            lease_duration=timedelta(seconds=effective.task_lease_seconds),
            max_attempts=effective.task_max_attempts,
            retry_base_delay=timedelta(seconds=effective.task_retry_base_seconds),
            retry_max_delay=timedelta(seconds=effective.task_retry_max_seconds),
            successful_check_interval=timedelta(
                seconds=effective.check_interval_seconds
            ),
            successful_refresh_ttl=timedelta(
                seconds=effective.successful_refresh_ttl_seconds
            ),
        )
        self.scheduler._policy = SchedulerPolicy(
            check_interval=timedelta(seconds=effective.check_interval_seconds),
            batch_size=effective.scheduler_batch_size,
        )
        self.notifier._max_attempts = effective.notification_max_attempts
        self.notifier._retry_base_delay = timedelta(
            seconds=effective.notification_retry_base_seconds
        )
        self.notifier._retry_max_delay = timedelta(
            seconds=effective.notification_retry_max_seconds
        )
        self.rate_limiter.update(effective)
        self.pow_pool.configure(
            enabled=(self.enable_pow_pool and effective.pow_mode == "pbkdf2_sha256"),
            difficulty=effective.pow_difficulty,
            pool_size=effective.pow_pool_size,
            refill_threshold_percent=effective.pow_pool_refill_threshold_percent,
        )
        self.lookup.configure_endpoint_retry(
            base=timedelta(seconds=effective.task_retry_base_seconds),
            maximum=timedelta(seconds=effective.task_retry_max_seconds),
        )
        self.lookup.configure_dns_upstreams(effective.dns_upstreams)
        return effective

    def _load_expected_migration_heads(self) -> set[str]:
        # 复用 create_alembic_config 统一解析打包进 wheel 内的 alembic.ini，避免安装后硬编码仓库路径失效。
        config = create_alembic_config(
            self.settings.database_config().build_connection()
        )
        return set(ScriptDirectory.from_config(config).get_heads())

    async def database_ready(self) -> bool:
        try:
            # 进程启动后代码包内的 Alembic Head 集合静态不变，仅首次探针在工作线程解析并缓存，
            # 避免高频 /health/ready 在事件循环上重复读盘扫描全部迁移脚本。
            heads = self._expected_migration_heads
            if heads is None:
                heads = await asyncio.to_thread(self._load_expected_migration_heads)
                self._expected_migration_heads = heads
            if len(heads) != 1:
                return False
            async with self.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
                revisions = (
                    (
                        await connection.execute(
                            text("SELECT version_num FROM alembic_version")
                        )
                    )
                    .scalars()
                    .all()
                )
        except Exception:  # noqa: BLE001 - readiness must never leak backend failures
            return False
        return set(revisions) == heads

    async def close(self) -> None:
        await self.pow_pool.close()
        await self.rate_limiter.close()
        await self.lookup.close()
        await self.engine.dispose()


def create_resources(settings: Settings, *, enable_pow_pool: bool = True) -> Resources:
    _ensure_auth_secrets(settings)

    assert settings.jwt_secret_key is not None
    assert settings.refresh_token_pepper is not None

    database = settings.database_config()
    engine = create_engine(database)
    sessions = create_session_factory(engine)

    async def load_oauth_configuration():
        # 凭据以现有全局设置表持久化；每次 OAuth 请求读取，避免多进程配置不同步。
        keys = (
            "site_url",
            "github_enabled",
            "linuxdo_enabled",
            "github_client_id",
            "github_client_secret",
            "linuxdo_client_id",
            "linuxdo_client_secret",
            "oauth_attempt_ttl_seconds",
        )
        async with sessions() as session:
            rows = (
                await session.execute(
                    select(GlobalSetting).where(GlobalSetting.key.in_(keys))
                )
            ).scalars()
            values = {row.key: row.value for row in rows}
        return (
            build_oauth_providers(values),
            values.get("site_url", "").rstrip("/"),
            int(values.get("oauth_attempt_ttl_seconds", "600")),
        )

    policies = RuntimePolicies()
    store = SqlAlchemyLookupStore(sessions)
    lookup = DomainLookup(store=store)
    lookup.configure_endpoint_retry(
        base=timedelta(seconds=policies.task_retry_base_seconds),
        maximum=timedelta(seconds=policies.task_retry_max_seconds),
    )
    lookup.configure_dns_upstreams(policies.dns_upstreams)
    unit_of_work = SqlAlchemyUnitOfWorkFactory(sessions)
    auth = AuthService(
        unit_of_work=unit_of_work,
        passwords=PasswordService(),
        access_tokens=AccessTokenService(
            secret=settings.jwt_secret_key.get_secret_value(),
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            ttl=timedelta(seconds=settings.access_token_ttl_seconds),
            clock_skew=timedelta(seconds=settings.jwt_clock_skew_seconds),
        ),
        refresh_tokens=RefreshTokenService(
            settings.refresh_token_pepper.get_secret_value()
        ),
        configuration=AuthConfiguration(
            registration_enabled=policies.registration_enabled,
            access_ttl=timedelta(seconds=settings.access_token_ttl_seconds),
            refresh_ttl=timedelta(seconds=settings.refresh_token_ttl_seconds),
        ),
    )
    return Resources(
        settings=settings,
        engine=engine,
        sessions=sessions,
        lookup=lookup,
        auth=auth,
        oauth=OAuthService(
            unit_of_work,
            auth,
            {},
            None,
            settings.api_prefix,
            600,
            configuration_loader=load_oauth_configuration,
        ),
        domains=DomainService(
            unit_of_work=unit_of_work,
            lookup=lookup,
            initial_task_max_attempts=policies.task_max_attempts,
        ),
        tasks=RefreshTaskService(
            unit_of_work=unit_of_work,
            lookup=lookup,
            policy=TaskExecutionPolicy(
                lease_duration=timedelta(seconds=policies.task_lease_seconds),
                max_attempts=policies.task_max_attempts,
                retry_base_delay=timedelta(seconds=policies.task_retry_base_seconds),
                retry_max_delay=timedelta(seconds=policies.task_retry_max_seconds),
                successful_check_interval=timedelta(
                    seconds=policies.check_interval_seconds
                ),
                successful_refresh_ttl=timedelta(
                    seconds=policies.successful_refresh_ttl_seconds
                ),
            ),
        ),
        scheduler=DomainSchedulerService(
            unit_of_work=unit_of_work,
            policy=SchedulerPolicy(
                check_interval=timedelta(seconds=policies.check_interval_seconds),
                batch_size=policies.scheduler_batch_size,
            ),
        ),
        notifications=NotificationRuleService(unit_of_work=unit_of_work),
        notifier=NotificationOutboxService(
            unit_of_work=unit_of_work,
            deliver=lambda message: deliver(message, sessions),
            max_attempts=policies.notification_max_attempts,
            retry_base_delay=timedelta(
                seconds=policies.notification_retry_base_seconds
            ),
            retry_max_delay=timedelta(seconds=policies.notification_retry_max_seconds),
        ),
        rate_limiter=create_rate_limiter(settings, policies),
        pow_pool=DeterministicPowPool(settings.jwt_secret_key.get_secret_value()),
        policies=policies,
        enable_pow_pool=enable_pow_pool,
    )


def _ensure_auth_secrets(settings: Settings) -> None:
    generated: list[str] = []
    if (
        settings.jwt_secret_key is None
        or not settings.jwt_secret_key.get_secret_value()
    ):
        settings.jwt_secret_key = SecretStr(
            secrets.token_urlsafe(_EPHEMERAL_SECRET_BYTES)
        )
        generated.append("DOMAINSMANAGER_JWT_SECRET_KEY")
    if (
        settings.refresh_token_pepper is None
        or not settings.refresh_token_pepper.get_secret_value()
    ):
        settings.refresh_token_pepper = SecretStr(
            secrets.token_urlsafe(_EPHEMERAL_SECRET_BYTES)
        )
        generated.append("DOMAINSMANAGER_REFRESH_TOKEN_PEPPER")
    if generated:
        logger.warning(
            "%s not configured; Configure these "
            "values in the environment or .env to preserve sessions.",
            ", ".join(generated),
        )
