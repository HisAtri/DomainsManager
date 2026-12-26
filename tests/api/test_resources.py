import logging

import pytest

from domainsmanager_api.resources import create_resources
from domainsmanager_api.settings import Settings


@pytest.mark.unit
@pytest.mark.parametrize(
    ("jwt_secret", "refresh_pepper", "generated_name"),
    [
        (None, "y", "JWT_SECRET_KEY"),
        ("", "y", "JWT_SECRET_KEY"),
        ("x", None, "REFRESH_TOKEN_PEPPER"),
        ("x", "", "REFRESH_TOKEN_PEPPER"),
    ],
)
def test_resource_factory_generates_missing_auth_secrets(
    jwt_secret: str | None,
    refresh_pepper: str | None,
    generated_name: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = Settings(
        _env_file=None,
        jwt_secret_key=jwt_secret,
        refresh_token_pepper=refresh_pepper,
    )

    with caplog.at_level(logging.WARNING, logger="domainsmanager_api.resources"):
        resources = create_resources(settings)

    assert resources.settings.jwt_secret_key is not None
    assert resources.settings.jwt_secret_key.get_secret_value()
    assert resources.settings.refresh_token_pepper is not None
    assert resources.settings.refresh_token_pepper.get_secret_value()
    assert generated_name in caplog.text
    assert "preserve sessions" in caplog.text


@pytest.mark.unit
def test_resource_factory_generates_distinct_auth_secrets() -> None:
    settings = Settings(_env_file=None)

    resources = create_resources(settings)

    assert resources.settings.jwt_secret_key is not None
    assert resources.settings.refresh_token_pepper is not None
    assert (
        resources.settings.jwt_secret_key.get_secret_value()
        != resources.settings.refresh_token_pepper.get_secret_value()
    )


@pytest.mark.unit
def test_resource_factory_preserves_configured_auth_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = Settings(
        _env_file=None,
        jwt_secret_key="configured-jwt",
        refresh_token_pepper="configured-pepper",
    )

    resources = create_resources(settings)

    assert resources.settings.jwt_secret_key is not None
    assert resources.settings.jwt_secret_key.get_secret_value() == "configured-jwt"
    assert resources.settings.refresh_token_pepper is not None
    assert (
        resources.settings.refresh_token_pepper.get_secret_value()
        == "configured-pepper"
    )
    assert not caplog.records


@pytest.mark.asyncio
async def test_ensure_fresh_policies_syncs_across_resource_instances(
    tmp_path,
) -> None:
    from datetime import UTC, datetime

    from domainsmanager_persistence.db import run_migrations
    from domainsmanager_persistence.models import GlobalSetting
    from tests.database import sqlite_database

    db_path = tmp_path / "sync-policies.db"
    await run_migrations(sqlite_database(db_path))
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(db_path),
        jwt_secret_key="x",
        refresh_token_pepper="y",
    )
    first = create_resources(settings)
    second = create_resources(settings)
    try:
        await first.reload_global_policies()
        await second.reload_global_policies()
        assert second.auth._configuration.registration_enabled is False

        async with first.sessions() as session:
            session.add(
                GlobalSetting(
                    key="registration_enabled",
                    value="true",
                    version=1,
                    updated_at=datetime.now(UTC),
                )
            )
            await session.commit()

        # 另一进程通过 ensure_fresh_policies 检测到版本摘要变化并重新加载。
        await second.ensure_fresh_policies(max_age_seconds=0)
        assert second.auth._configuration.registration_enabled is True
    finally:
        await first.close()
        await second.close()


@pytest.mark.unit
def test_cli_rejects_multi_worker_without_explicit_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import domainsmanager_api.cli as cli_module

    monkeypatch.setenv("DOMAINSMANAGER_WORKERS", "2")
    monkeypatch.setattr(
        cli_module,
        "get_settings",
        lambda: Settings(
            _env_file=None, jwt_secret_key=None, refresh_token_pepper=None
        ),
    )
    with pytest.raises(SystemExit, match="must be configured"):
        cli_module.main()
