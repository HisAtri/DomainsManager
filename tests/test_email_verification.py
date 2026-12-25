from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from domainsmanager_api.email_verification import (
    begin,
    confirm,
    resend_available,
    validate_allowlist,
    validate_site_url,
)
from domainsmanager_persistence.db import (
    create_engine,
    create_session_factory,
    run_migrations,
)
from domainsmanager_persistence.models import AppUser, EmailVerificationChallenge
from tests.database import sqlite_database


@pytest.mark.asyncio
async def test_verification_promotes_pending_email_once(tmp_path: Path) -> None:
    database = sqlite_database(tmp_path / "verification.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    user_id = uuid4()
    now = datetime(2026, 8, 30, tzinfo=UTC)
    try:
        async with sessions() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="verify",
                    username_normalized="verify",
                    password_hash="hash",
                    email="old@example.test",
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        async with sessions() as session:
            link = await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
            token = link.split("#token=", 1)[1]
        async with sessions() as session:
            assert not await resend_available(session, user_id)
        async with sessions() as session:
            user = await confirm(session, token)
            assert user.email == "new@example.test"
            assert user.pending_email is None
            assert user.email_verified_at is not None
        async with sessions() as session:
            assert (
                await session.execute(
                    select(AppUser.email).where(AppUser.id == user_id)
                )
            ).scalar_one() == "new@example.test"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_resending_keeps_previous_verification_links_valid(
    tmp_path: Path,
) -> None:
    database = sqlite_database(tmp_path / "verification-resend.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    user_id = uuid4()
    now = datetime(2026, 8, 30, tzinfo=UTC)
    try:
        async with sessions() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="resend",
                    username_normalized="resend",
                    password_hash="hash",
                    email=None,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        async with sessions() as session:
            first = await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
        async with sessions() as session:
            second = await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
        assert first != second
        async with sessions() as session:
            user = await confirm(session, first.split("#token=", 1)[1])
            assert user.email == "new@example.test"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_legacy_resend_invalidated_link_is_recovered_while_email_is_pending(
    tmp_path: Path,
) -> None:
    database = sqlite_database(tmp_path / "verification-legacy-resend.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    user_id = uuid4()
    now = datetime.now(UTC)
    try:
        async with sessions() as session:
            session.add(
                AppUser(
                    id=user_id,
                    username="legacy-resend",
                    username_normalized="legacy-resend",
                    password_hash="hash",
                    email=None,
                    role="user",
                    preferences={},
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.commit()
        async with sessions() as session:
            first_link = await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
            await begin(
                session,
                user_id=user_id,
                email="new@example.test",
                site_url="https://console.example.test",
            )
            challenges = (
                (
                    await session.execute(
                        select(EmailVerificationChallenge).order_by(
                            EmailVerificationChallenge.created_at
                        )
                    )
                )
                .scalars()
                .all()
            )
            challenges[0].consumed_at = challenges[1].created_at
            await session.commit()
        async with sessions() as session:
            user = await confirm(session, first_link.split("#token=", 1)[1])
            assert user.email == "new@example.test"
            assert user.pending_email is None
        async with sessions() as session:
            with pytest.raises(HTTPException):
                await confirm(session, first_link.split("#token=", 1)[1])
    finally:
        await engine.dispose()


def test_allowlist_and_site_url_validation() -> None:
    validate_allowlist("person@gmail.com", "@gmail.com\n@example.org")
    with pytest.raises(HTTPException):
        validate_allowlist("person@invalid.test", "@gmail.com")
    assert (
        validate_site_url("https://console.example.test/")
        == "https://console.example.test"
    )
    with pytest.raises(ValueError):
        validate_site_url("https://user:pass@example.test")


@pytest.mark.asyncio
async def test_setting_values_parses_false_boolean_string(tmp_path: Path) -> None:
    from domainsmanager_api.email_verification import setting_values
    from domainsmanager_api.settings import Settings
    from domainsmanager_persistence.models import GlobalSetting

    database = sqlite_database(tmp_path / "verification-bool.db")
    await run_migrations(database)
    engine = create_engine(database)
    sessions = create_session_factory(engine)
    now = datetime.now(UTC)
    try:
        async with sessions() as session:
            session.add(
                GlobalSetting(
                    key="email_verification_enabled",
                    value="false",
                    version=1,
                    updated_at=now,
                )
            )
            await session.commit()
        async with sessions() as session:
            values = await setting_values(
                session,
                Settings(
                    _env_file=None,
                    email_verification_enabled=True,
                ),
            )
            assert values["email_verification_enabled"] is False
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.api
async def test_register_validates_email_before_creating_account_and_defers_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    import domainsmanager_api.api.auth as auth_api
    from domainsmanager_api.main import create_app
    from domainsmanager_api.settings import Settings

    sent: list[tuple[str, str]] = []

    async def fake_send(recipient: str, link: str, _settings, _sessions) -> None:
        sent.append((recipient, link))

    monkeypatch.setattr(auth_api, "send_verification_email", fake_send)

    database = tmp_path / "register-verify.db"
    await run_migrations(sqlite_database(database))
    engine = create_engine(sqlite_database(database))
    sessions = create_session_factory(engine)
    try:
        async with sessions() as session:
            from domainsmanager_persistence.models import GlobalSetting

            session.add(
                GlobalSetting(
                    key="site_url",
                    value="https://console.example.test",
                    version=1,
                    updated_at=datetime.now(UTC),
                )
            )
            await session.commit()
    finally:
        await engine.dispose()
    client = TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(database),
                jwt_secret_key="x",
                refresh_token_pepper="y",
                registration_enabled=True,
                email_verification_enabled=True,
                email_domain_allowlist="@gmail.com",
            )
        )
    )
    with client:
        missing = client.post(
            "/api/v1/auth/register",
            json={"username": "noemail", "password": "Password123!"},
        )
        assert missing.status_code == 422
        assert missing.json()["code"] == "email_verification_required"
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "noemail", "password": "Password123!"},
            ).status_code
            == 401
        )

        disallowed = client.post(
            "/api/v1/auth/register",
            json={
                "username": "badmail",
                "password": "Password123!",
                "email": "bad@blocked.org",
            },
        )
        assert disallowed.status_code == 422
        assert disallowed.json()["code"] == "email_domain_not_allowed"
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "badmail", "password": "Password123!"},
            ).status_code
            == 401
        )

        allowed = client.post(
            "/api/v1/auth/register",
            json={
                "username": "goodmail",
                "password": "Password123!",
                "email": "alice@gmail.com",
            },
        )
        assert allowed.status_code == 201
        user = allowed.json()["user"]
        assert user["email"] is None
        assert user["email_verified_at"] is None
        assert user["pending_email"] == "alice@gmail.com"
        assert len(sent) == 1
        assert sent[0][0] == "alice@gmail.com"
