import logging
import re
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from domainsmanager_api.main import create_app
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import run_migrations
from tests.database import seed_global_settings, sqlite_database


async def make_client(
    tmp_path: Path,
    *,
    registration_enabled: bool = True,
    bootstrap_admin_username: str | None = None,
    bootstrap_admin_password: str | None = None,
    email_verification_enabled: bool = False,
    site_url: str | None = None,
):
    database = tmp_path / "auth-api.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    overrides: dict[str, object] = {
        "registration_enabled": registration_enabled,
        "email_verification_enabled": email_verification_enabled,
    }
    if site_url is not None:
        overrides["site_url"] = site_url
    await seed_global_settings(db_config, **overrides)
    settings = Settings(
        _env_file=None,
        database_type="sqlite",
        database_path=str(database),
        jwt_secret_key="x" * 32,
        refresh_token_pepper="y" * 32,
        bootstrap_admin_username=bootstrap_admin_username,
        bootstrap_admin_password=bootstrap_admin_password,
    )
    return TestClient(create_app(settings))


@pytest.mark.asyncio
@pytest.mark.api
async def test_registration_email_link_confirms_through_http_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    delivered: list[tuple[str, str]] = []

    def capture_rendered_email(
        recipient: str,
        subject: str,
        text: str,
        html: str,
        settings: object,
    ) -> None:
        del subject, text, settings
        delivered.append((recipient, html))

    monkeypatch.setattr(
        "domainsmanager_api.notifier._send_rendered_email",
        capture_rendered_email,
    )
    client = await make_client(
        tmp_path,
        email_verification_enabled=True,
        site_url="https://console.example.test",
    )
    with client:
        registered = client.post(
            "/api/v1/auth/register",
            json={
                "username": "verify-through-api",
                "password": "123456",
                "email": "verify@example.com",
            },
        )
        assert registered.status_code == 201
        assert registered.json()["user"]["pending_email"] == "verify@example.com"
        assert len(delivered) == 1

        recipient, email_html = delivered[0]
        assert recipient == "verify@example.com"
        match = re.search(r'href="([^"]+/email/verify#token=[^"]+)"', email_html)
        assert match is not None
        verification_url = unescape(match.group(1))
        token = parse_qs(urlsplit(verification_url).fragment)["token"][0]
        confirmed = client.post(
            "/api/v1/auth/email-verifications/confirm",
            json={"token": token},
        )
        assert confirmed.status_code == 200
        assert confirmed.json() == {
            "status": "verified",
            "email": "verify@example.com",
            "pending_email": None,
        }

        replay = client.post(
            "/api/v1/auth/email-verifications/confirm",
            json={"token": token},
        )
        assert replay.status_code == 422


@pytest.mark.asyncio
@pytest.mark.api
async def test_authentication_endpoints_are_not_application_rate_limited(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        for request_id in ("rate-limit-01", "rate-limit-02", "rate-limit-03"):
            response = client.post(
                "/api/v1/auth/login",
                data={"username": "missing", "password": "wrong"},
                headers={"X-Request-ID": request_id},
            )
            assert response.status_code == 401

        register = client.post(
            "/api/v1/auth/register",
            json={"username": "authentication-unlimited", "password": "123456"},
        )
        assert register.status_code == 201


@pytest.mark.asyncio
@pytest.mark.api
async def test_register_me_settings_refresh_and_logout(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        registered = client.post(
            "/api/v1/auth/register",
            json={
                "username": "Test.User",
                "password": "123456",
                "email": "user@example.com",
            },
            headers={"X-Request-ID": "request-1234"},
        )
        assert registered.status_code == 201
        assert registered.headers["Cache-Control"] == "no-store"
        assert registered.headers["Pragma"] == "no-cache"
        assert registered.headers["Location"].endswith("/api/v1/auth/me")
        assert registered.headers["X-Request-ID"] == "request-1234"
        payload = registered.json()
        access_token = payload["tokens"]["access_token"]
        assert "refresh_token" not in payload["tokens"]
        refresh_token = client.cookies.get("domainsmanager_refresh")
        assert refresh_token is not None
        cookie = registered.headers["set-cookie"]
        assert "HttpOnly" in cookie
        assert "SameSite=lax" in cookie
        assert "Path=/api/v1/auth" in cookie

        me = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert me.status_code == 200
        assert me.json()["username"] == "Test.User"
        assert me.json()["role"] == "user"

        settings = client.patch(
            "/api/v1/auth/me/settings",
            json={
                "timezone": "Asia/Shanghai",
                "expiration_warning_days": [30, 7, 1],
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert settings.status_code == 200
        assert settings.json() == {
            "locale": "zh-CN",
            "timezone": "Asia/Shanghai",
            "default_monitor_enabled": True,
            "expiration_warning_days": [30, 7, 1],
        }

        rotated = client.post(
            "/api/v1/auth/token/refresh",
        )
        assert rotated.status_code == 200
        rotated_payload = rotated.json()
        rotated_access = rotated_payload["access_token"]
        assert "refresh_token" not in rotated_payload
        rotated_refresh = client.cookies.get("domainsmanager_refresh")
        assert rotated_refresh is not None and rotated_refresh != refresh_token

        client.cookies.set(
            "domainsmanager_refresh",
            refresh_token,
            domain="testserver.local",
            path="/api/v1/auth",
        )
        replay = client.post("/api/v1/auth/token/refresh")
        assert replay.status_code == 401
        assert replay.json()["code"] == "refresh_token_replayed"
        assert replay.headers["WWW-Authenticate"] == "Bearer"

        revoked = client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {rotated_access}"},
        )
        assert revoked.status_code == 401

        logout = client.post(
            "/api/v1/auth/logout",
        )
        assert logout.status_code == 204
        assert "Max-Age=0" in logout.headers["set-cookie"]

        unavailable = client.post("/api/v1/auth/token/refresh")
        assert unavailable.status_code == 401


@pytest.mark.asyncio
@pytest.mark.api
async def test_login_change_password_and_profile_patch(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": "test-user", "password": "123456"},
        ).json()
        access_token = registered["tokens"]["access_token"]

        login = client.post(
            "/api/v1/auth/login",
            data={"username": "test-user", "password": "123456"},
        )
        assert login.status_code == 200
        assert login.headers["Cache-Control"] == "no-store"

        profile = client.patch(
            "/api/v1/auth/me",
            json={"email": "new@example.com"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert profile.status_code == 200
        assert profile.json()["email"] == "new@example.com"

        changed = client.post(
            "/api/v1/auth/me/password",
            json={"current_password": "123456", "new_password": "654321"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert changed.status_code == 200
        assert changed.headers["Cache-Control"] == "no-store"
        new_token = changed.json()["access_token"]
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {new_token}"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {access_token}"},
            ).status_code
            == 401
        )

        old_login = client.post(
            "/api/v1/auth/login",
            data={"username": "test-user", "password": "123456"},
        )
        assert old_login.status_code == 401
        assert old_login.json()["code"] == "invalid_credentials"
        new_login = client.post(
            "/api/v1/auth/login",
            data={"username": "test-user", "password": "654321"},
        )
        assert new_login.status_code == 200


@pytest.mark.asyncio
@pytest.mark.api
async def test_registration_disabled_and_validation_errors(tmp_path: Path) -> None:
    client = await make_client(tmp_path, registration_enabled=False)
    with client:
        disabled = client.post(
            "/api/v1/auth/register",
            json={"username": "test-user", "password": "123456"},
        )
        assert disabled.status_code == 403
        assert disabled.json()["code"] == "registration_disabled"

        too_short = client.post(
            "/api/v1/auth/register",
            json={"username": "test-user", "password": "12345"},
        )
        assert too_short.status_code == 422

        missing_token = client.get("/api/v1/auth/me")
        assert missing_token.status_code == 401
        assert missing_token.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.asyncio
@pytest.mark.api
async def test_invalid_settings_are_rejected_before_persistence(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": "test-user", "password": "123456"},
        ).json()
        headers = {"Authorization": f"Bearer {registered['tokens']['access_token']}"}

        for payload in (
            {"timezone": None},
            {"timezone": "Not/A-Timezone"},
            {"expiration_warning_days": [7, 7]},
            {"expiration_warning_days": [0]},
            {"expiration_warning_days": [30, 0]},
        ):
            response = client.patch(
                "/api/v1/auth/me/settings",
                json=payload,
                headers=headers,
            )
            assert response.status_code == 422

        settings = client.get("/api/v1/auth/me/settings", headers=headers)
        assert settings.status_code == 200
        assert settings.json() == {
            "locale": "zh-CN",
            "timezone": "UTC",
            "default_monitor_enabled": True,
            "expiration_warning_days": [],
        }


@pytest.mark.asyncio
@pytest.mark.api
async def test_bootstrap_admin_is_only_applied_to_empty_database(
    tmp_path: Path,
) -> None:
    captured: list[logging.LogRecord] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record)

    handler = CaptureHandler()
    bootstrap_logger = logging.getLogger("domainsmanager.bootstrap")
    client = await make_client(
        tmp_path,
        registration_enabled=False,
        bootstrap_admin_username="admin",
        bootstrap_admin_password="123456",
    )
    bootstrap_logger.addHandler(handler)
    try:
        with client:
            login = client.post(
                "/api/v1/auth/login",
                data={"username": "admin", "password": "123456"},
            )
            assert login.status_code == 200
            assert login.json()["user"]["role"] == "admin"
        assert captured == []

        second = await make_client(
            tmp_path,
            registration_enabled=False,
            bootstrap_admin_username="different-admin",
            bootstrap_admin_password="654321",
        )
        with second:
            original = second.post(
                "/api/v1/auth/login",
                data={"username": "admin", "password": "123456"},
            )
            different = second.post(
                "/api/v1/auth/login",
                data={"username": "different-admin", "password": "654321"},
            )
            assert original.status_code == 200
            assert different.status_code == 401
        assert captured == []
    finally:
        bootstrap_logger.removeHandler(handler)


@pytest.mark.asyncio
@pytest.mark.api
async def test_profile_email_update_enforces_verification_resend_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    async def fake_send(email: str, link: str, sessions) -> None:  # type: ignore[no-untyped-def]
        del link, sessions
        sent.append(email)

    monkeypatch.setattr(
        "domainsmanager_api.api.auth.send_verification_email", fake_send
    )
    database = tmp_path / "auth-cooldown.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(
        db_config,
        registration_enabled=True,
        email_verification_enabled=True,
        site_url="https://domains.example.com",
    )
    client = TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(database),
                jwt_secret_key="x" * 32,
                refresh_token_pepper="y" * 32,
            )
        )
    )
    with client:
        registered = client.post(
            "/api/v1/auth/register",
            json={
                "username": "cooldown-user",
                "password": "password123",
                "email": "first@example.com",
            },
        )
        assert registered.status_code == 201
        headers = {
            "Authorization": f"Bearer {registered.json()['tokens']['access_token']}"
        }
        assert sent == ["first@example.com"]

        second = client.patch(
            "/api/v1/auth/me",
            json={"email": "second@example.com"},
            headers=headers,
        )
        assert second.status_code == 429
        assert second.json()["code"] == "email_verification_resend_cooldown"
        assert second.headers["Retry-After"] == "60"
        assert sent == ["first@example.com"]


@pytest.mark.asyncio
@pytest.mark.api
async def test_refresh_and_logout_reject_cross_site_origin(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": "csrf-user", "password": "password123"},
        )
        assert registered.status_code == 201

        cross_refresh = client.post(
            "/api/v1/auth/token/refresh",
            headers={"Origin": "https://evil.example"},
        )
        assert cross_refresh.status_code == 403
        assert cross_refresh.json()["code"] == "csrf_origin_mismatch"

        cross_logout = client.post(
            "/api/v1/auth/logout",
            headers={"Origin": "https://evil.example"},
        )
        assert cross_logout.status_code == 403
        assert cross_logout.json()["code"] == "csrf_origin_mismatch"

        same_refresh = client.post(
            "/api/v1/auth/token/refresh",
            headers={"Origin": "http://testserver"},
        )
        assert same_refresh.status_code == 200

        same_logout = client.post(
            "/api/v1/auth/logout",
            headers={"Origin": "http://testserver"},
        )
        assert same_logout.status_code == 204


@pytest.mark.asyncio
@pytest.mark.api
async def test_refresh_and_logout_respect_sec_fetch_site_behind_host_rewrite(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": "fetch-site-user", "password": "password123"},
        )
        assert registered.status_code == 201

        for sec_fetch_site in ("cross-site", "same-site"):
            blocked_refresh = client.post(
                "/api/v1/auth/token/refresh",
                headers={
                    "Origin": "https://evil.example",
                    "Sec-Fetch-Site": sec_fetch_site,
                },
            )
            assert blocked_refresh.status_code == 403
            assert blocked_refresh.json()["code"] == "csrf_origin_mismatch"

            blocked_logout = client.post(
                "/api/v1/auth/logout",
                headers={
                    "Origin": "https://evil.example",
                    "Sec-Fetch-Site": sec_fetch_site,
                },
            )
            assert blocked_logout.status_code == 403
            assert blocked_logout.json()["code"] == "csrf_origin_mismatch"

        null_origin = client.post(
            "/api/v1/auth/token/refresh",
            headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"},
        )
        assert null_origin.status_code == 403
        assert null_origin.json()["code"] == "csrf_origin_mismatch"

        proxied_refresh = client.post(
            "/api/v1/auth/token/refresh",
            headers={
                "Origin": "http://localhost:5173",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert proxied_refresh.status_code == 200

        proxied_logout = client.post(
            "/api/v1/auth/logout",
            headers={
                "Origin": "http://localhost:5173",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert proxied_logout.status_code == 204


@pytest.mark.asyncio
@pytest.mark.api
async def test_login_rejects_oversized_anti_bot_and_escape_form_fields(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        for field, value in (
            ("captcha_token", "a" * 2049),
            ("captcha_answer", "a" * 33),
            ("turnstile_token", "a" * 4097),
            ("escape_token", "a" * 257),
        ):
            response = client.post(
                "/api/v1/auth/login",
                data={"username": "admin", "password": "password123", field: value},
            )
            assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.api
async def test_default_bootstrap_admin_logs_random_password_once(
    tmp_path: Path,
) -> None:
    captured: list[logging.LogRecord] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record)

    handler = CaptureHandler()
    bootstrap_logger = logging.getLogger("domainsmanager.bootstrap")
    client = await make_client(
        tmp_path,
        registration_enabled=False,
    )
    bootstrap_logger.addHandler(handler)
    try:
        with client:
            assert len(captured) == 1
            assert captured[0].levelno == logging.WARNING
            match = re.search(
                r"username=(admin)\s+password=([A-Za-z0-9]{12})\b",
                captured[0].getMessage(),
            )
            assert match is not None
            username, password = match.group(1), match.group(2)

            login = client.post(
                "/api/v1/auth/login",
                data={"username": username, "password": password},
            )
            assert login.status_code == 200
            assert login.json()["user"]["role"] == "admin"

        captured.clear()
        second = await make_client(
            tmp_path,
            registration_enabled=False,
        )
        with second:
            assert captured == []
            login = second.post(
                "/api/v1/auth/login",
                data={"username": username, "password": password},
            )
            assert login.status_code == 200
            assert login.json()["user"]["role"] == "admin"
    finally:
        bootstrap_logger.removeHandler(handler)
