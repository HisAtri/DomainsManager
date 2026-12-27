from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from domainsmanager_persistence.database_config import (
    DatabaseConfig,
    DatabaseSSLMode,
    DatabaseType,
)


class Settings(BaseSettings):
    """无数据库全新启动必需的基础设施配置。

    业务运行策略统一由 `global_setting` 表与 `RuntimePolicies` 驱动，禁止在此处重新引入。
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="DOMAINSMANAGER_",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "DomainsManager"
    app_version: str = "0.1.0"
    database_type: DatabaseType = DatabaseType.SQLITE
    database_host: str | None = None
    database_port: int = Field(default=5432, ge=1, le=65535)
    database_name: str | None = None
    database_user: str | None = None
    database_password: SecretStr | None = None
    database_path: str | None = "domainsmanager.db"
    database_ssl_mode: DatabaseSSLMode = DatabaseSSLMode.DISABLE
    database_ssl_ca: Path | None = None
    database_pool_size: int = Field(default=5, ge=1)
    database_max_overflow: int = Field(default=10, ge=0)
    database_pool_timeout: float = Field(default=30.0, gt=0)
    database_pool_recycle: int = Field(default=1800, ge=-1)
    database_connect_timeout: float = Field(default=10.0, gt=0)
    database_command_timeout: float = Field(default=30.0, gt=0)
    migrate_on_startup: bool = False
    server_host: str = "127.0.0.1"
    server_port: int = Field(default=7920, ge=1, le=65535)
    jwt_secret_key: SecretStr | None = None
    refresh_token_pepper: SecretStr | None = None
    jwt_issuer: str = "domainsmanager"
    jwt_audience: str = "domainsmanager-api"
    access_token_ttl_seconds: int = Field(default=900, ge=60)
    refresh_token_ttl_seconds: int = Field(default=2_592_000, ge=60)
    jwt_clock_skew_seconds: int = Field(default=30, ge=0, le=300)
    rate_limit_backend: Literal["memory", "redis"] = "memory"
    rate_limit_redis_url: str | None = None
    rate_limit_redis_key_prefix: str = Field(
        default="domainsmanager:rate-limit", min_length=1, max_length=128
    )
    refresh_cookie_name: str = Field(
        default="domainsmanager_refresh", min_length=1, max_length=128
    )
    # Set this to true in HTTPS deployments. It remains false by default so the
    # bundled HTTP development server can authenticate through Vite's proxy.
    refresh_cookie_secure: bool = False
    refresh_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    bootstrap_admin_username: str | None = None
    bootstrap_admin_password: SecretStr | None = None
    request_id_header: str = "X-Request-ID"
    docs_enabled: bool = False
    cors_origins: list[str] = Field(default_factory=list)
    api_prefix: str = Field(default="/api/v1", pattern=r"^/[a-z0-9/_-]+$")
    frontend_dist_path: Path | None = None

    def database_config(self) -> DatabaseConfig:
        return DatabaseConfig(
            type=self.database_type,
            host=self.database_host,
            port=self.database_port,
            name=self.database_name,
            user=self.database_user,
            password=self.database_password,
            path=(
                self.database_path
                if self.database_type is DatabaseType.SQLITE
                else None
            ),
            ssl_mode=self.database_ssl_mode,
            ssl_ca=self.database_ssl_ca,
            pool_size=self.database_pool_size,
            max_overflow=self.database_max_overflow,
            pool_timeout=self.database_pool_timeout,
            pool_recycle=self.database_pool_recycle,
            connect_timeout=self.database_connect_timeout,
            command_timeout=self.database_command_timeout,
        )

    @model_validator(mode="after")
    def validate_settings(self) -> "Settings":
        username_set = self.bootstrap_admin_username is not None
        password_set = self.bootstrap_admin_password is not None
        if username_set != password_set:
            raise ValueError(
                "bootstrap admin username and password must be configured together"
            )
        if "*" in self.cors_origins:
            raise ValueError(
                "cors_origins cannot include '*' when credentials are enabled"
            )
        if self.refresh_cookie_samesite == "none" and not self.refresh_cookie_secure:
            raise ValueError(
                "refresh_cookie_secure must be true when refresh_cookie_samesite is 'none'"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
