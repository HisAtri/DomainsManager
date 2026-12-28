import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from domainsmanager_api.main import create_app
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import run_migrations
from tests.database import sqlite_database


def make_client(tmp_path: Path) -> TestClient:
    database = tmp_path / "site-config.db"
    asyncio.run(run_migrations(sqlite_database(database)))
    return TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(database),
                jwt_secret_key="x",
                refresh_token_pepper="y",
                bootstrap_admin_username="admin",
                bootstrap_admin_password="123456",
            )
        )
    )


@pytest.mark.api
def test_public_site_config_uses_defaults_and_etag(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        response = client.get("/api/v1/site/config")
        assert response.status_code == 200
        assert response.json()["site_name"] == "DomainsManager"
        assert response.json()["registration_enabled"] is False
        assert response.json()["smtp_enabled"] is True
        assert response.json()["site_logo"] == "/default.svg"
        assert response.json()["footer_links"] == []
        assert response.headers["etag"]

        not_modified = client.get(
            "/api/v1/site/config", headers={"If-None-Match": response.headers["etag"]}
        )
        assert not_modified.status_code == 304


@pytest.mark.api
def test_admin_updates_site_settings_and_public_config(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        login = client.post(
            "/api/v1/auth/login", data={"username": "admin", "password": "123456"}
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        current = client.get("/api/v1/admin/settings", headers=headers)
        versions = {item["key"]: item["version"] for item in current.json()}
        updated = client.put(
            "/api/v1/admin/settings",
            headers=headers,
            json={
                "settings": [
                    {
                        "key": "site_name",
                        "value": "我的域名",
                        "version": versions["site_name"],
                    },
                    {
                        "key": "footer_links",
                        "value": [{"label": "项目主页", "url": "https://example.com"}],
                        "version": versions["footer_links"],
                    },
                    {
                        "key": "custom_css",
                        "value": ".brand { color: red; }",
                        "version": versions["custom_css"],
                    },
                ]
            },
        )
        assert updated.status_code == 200
        by_key = {item["key"]: item for item in updated.json()}
        assert by_key["footer_links"]["editor"] == "links"
        assert by_key["custom_css"]["language"] == "css"

        public = client.get("/api/v1/site/config")
        assert public.json()["site_name"] == "我的域名"
        assert public.json()["registration_enabled"] is False
        assert public.json()["footer_links"] == [
            {"label": "项目主页", "url": "https://example.com"}
        ]
        assert public.json()["custom_css"] == ".brand { color: red; }"

        versions = {item["key"]: item["version"] for item in updated.json()}
        enabled = client.put(
            "/api/v1/admin/settings",
            headers=headers,
            json={
                "settings": [
                    {
                        "key": "registration_enabled",
                        "value": True,
                        "version": versions["registration_enabled"],
                    },
                    {
                        "key": "smtp_enabled",
                        "value": False,
                        "version": versions["smtp_enabled"],
                    },
                ]
            },
        )
        assert enabled.status_code == 200
        assert client.get("/api/v1/site/config").json()["registration_enabled"] is True
        assert client.get("/api/v1/site/config").json()["smtp_enabled"] is False


@pytest.mark.api
def test_admin_saves_turnstile_keys_as_plaintext(
    tmp_path: Path,
) -> None:
    with make_client(tmp_path) as client:
        login = client.post(
            "/api/v1/auth/login", data={"username": "admin", "password": "123456"}
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        settings = client.get("/api/v1/admin/settings", headers=headers).json()
        versions = {item["key"]: item["version"] for item in settings}
        response = client.put(
            "/api/v1/admin/settings",
            headers=headers,
            json={
                "settings": [
                    {
                        "key": "anti_bot_mode",
                        "value": "turnstile",
                        "version": versions["anti_bot_mode"],
                    },
                    {
                        "key": "turnstile_site_key",
                        "value": "site-key",
                        "version": versions["turnstile_site_key"],
                    },
                    {
                        "key": "turnstile_secret_key",
                        "value": "secret-key",
                        "version": versions["turnstile_secret_key"],
                    },
                ]
            },
        )
        assert response.status_code == 200
        by_key = {item["key"]: item for item in response.json()}
        assert by_key["turnstile_secret_key"]["value"] == "secret-key"

        response = client.put(
            "/api/v1/admin/settings",
            headers=headers,
            json={
                "settings": [
                    {
                        "key": "anti_bot_mode",
                        "value": "image_captcha",
                        "version": by_key["anti_bot_mode"]["version"],
                    },
                    {
                        "key": "captcha_rotate",
                        "value": False,
                        "version": by_key["captcha_rotate"]["version"],
                    },
                ]
            },
        )
        assert response.status_code == 200
        by_key = {item["key"]: item for item in response.json()}
        assert by_key["turnstile_site_key"]["value"] == "site-key"
        assert by_key["turnstile_site_key"]["version"] == 1
        assert by_key["turnstile_secret_key"]["value"] == "secret-key"
        assert by_key["turnstile_secret_key"]["version"] == 1

        current = client.get("/api/v1/admin/settings", headers=headers)
        assert current.status_code == 200
        current_by_key = {item["key"]: item for item in current.json()}
        assert current_by_key["turnstile_site_key"]["value"] == "site-key"
        assert current_by_key["turnstile_secret_key"]["value"] == "secret-key"


@pytest.mark.api
def test_footer_links_reject_unsafe_urls(tmp_path: Path) -> None:
    with make_client(tmp_path) as client:
        login = client.post(
            "/api/v1/auth/login", data={"username": "admin", "password": "123456"}
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        settings = client.get("/api/v1/admin/settings", headers=headers).json()
        version = next(
            item["version"] for item in settings if item["key"] == "footer_links"
        )
        response = client.put(
            "/api/v1/admin/settings/footer_links",
            headers={**headers, "If-Match": str(version)},
            json={"value": [{"label": "bad", "url": "javascript:alert(1)"}]},
        )
        assert response.status_code == 422


@pytest.mark.api
def test_site_config_etag_changes_for_anti_bot_and_email_verification(
    tmp_path: Path,
) -> None:
    with make_client(tmp_path) as client:
        login = client.post(
            "/api/v1/auth/login", data={"username": "admin", "password": "123456"}
        )
        headers = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
        first = client.get("/api/v1/site/config")
        assert first.status_code == 200
        assert first.json()["email_verification_enabled"] is False
        etag_1 = first.headers["ETag"]
        assert (
            client.get(
                "/api/v1/site/config", headers={"If-None-Match": etag_1}
            ).status_code
            == 304
        )

        # 先配置 Turnstile 密钥再切换模式，验证 anti_bot_mode 与 turnstile_site_key 变更均使旧 ETag 失效。
        assert (
            client.put(
                "/api/v1/admin/settings",
                json={
                    "settings": [
                        {"key": "turnstile_site_key", "version": 0, "value": "pk_init"},
                        {
                            "key": "turnstile_secret_key",
                            "version": 0,
                            "value": "sk_init",
                        },
                    ]
                },
                headers=headers,
            ).status_code
            == 200
        )
        updated_bot = client.put(
            "/api/v1/admin/settings/anti_bot_mode",
            json={"value": "turnstile"},
            headers={**headers, "If-Match": "0"},
        )
        assert updated_bot.status_code == 200
        second = client.get("/api/v1/site/config", headers={"If-None-Match": etag_1})
        assert second.status_code == 200
        assert second.json()["anti_bot_mode"] == "turnstile"
        etag_2 = second.headers["ETag"]
        assert etag_2 != etag_1

        updated_key = client.put(
            "/api/v1/admin/settings/turnstile_site_key",
            json={"value": "pk_test_123"},
            headers={**headers, "If-Match": "1"},
        )
        assert updated_key.status_code == 200
        third = client.get("/api/v1/site/config", headers={"If-None-Match": etag_2})
        assert third.status_code == 200
        assert third.json()["turnstile_site_key"] == "pk_test_123"
        etag_3 = third.headers["ETag"]
        assert etag_3 != etag_2

        updated_verify = client.put(
            "/api/v1/admin/settings/email_verification_enabled",
            json={"value": True},
            headers={**headers, "If-Match": "0"},
        )
        assert updated_verify.status_code == 200
        fourth = client.get("/api/v1/site/config", headers={"If-None-Match": etag_3})
        assert fourth.status_code == 200
        assert fourth.json()["email_verification_enabled"] is True
        assert fourth.json()["pow_mode"] == "disabled"
        etag_4 = fourth.headers["ETag"]

        updated_pow = client.put(
            "/api/v1/admin/settings/pow_mode",
            json={"value": "pbkdf2_sha256"},
            headers={**headers, "If-Match": "0"},
        )
        assert updated_pow.status_code == 200
        fifth = client.get("/api/v1/site/config", headers={"If-None-Match": etag_4})
        assert fifth.status_code == 200
        assert fifth.json()["pow_mode"] == "pbkdf2_sha256"
        assert fifth.headers["ETag"] != etag_4
