from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from altcha import Challenge, Payload, create_challenge, solve_challenge
from fastapi.testclient import TestClient

from domainsmanager_api.main import create_app
from domainsmanager_api.settings import Settings
from domainsmanager_persistence.db import run_migrations
from tests.database import seed_global_settings, sqlite_database

SECRET = "x"


async def make_client(tmp_path: Path) -> TestClient:
    database = tmp_path / "anti-bot-api.db"
    db_config = sqlite_database(database)
    await run_migrations(db_config)
    await seed_global_settings(db_config, registration_enabled=True)
    return TestClient(
        create_app(
            Settings(
                _env_file=None,
                database_type="sqlite",
                database_path=str(database),
                jwt_secret_key=SECRET,
                refresh_token_pepper="y",
                bootstrap_admin_username="pow-admin",
                bootstrap_admin_password="123456",
            )
        )
    )


def user_headers(client: TestClient, username: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "123456"},
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['tokens']['access_token']}"}


def admin_headers(client: TestClient) -> dict[str, str]:
    login = client.post(
        "/api/v1/auth/login",
        data={"username": "pow-admin", "password": "123456"},
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}


def enable_pow(
    client: TestClient, headers: dict[str, str] | None = None
) -> dict[str, str]:
    auth_headers = headers or admin_headers(client)
    settings = client.get("/api/v1/admin/settings", headers=auth_headers).json()
    versions = {item["key"]: item["version"] for item in settings}
    response = client.put(
        "/api/v1/admin/settings",
        headers=auth_headers,
        json={
            "settings": [
                {
                    "key": "anti_bot_mode",
                    "value": "image_captcha",
                    "version": versions["anti_bot_mode"],
                },
                {
                    "key": "pow_mode",
                    "value": "pbkdf2_sha256",
                    "version": versions["pow_mode"],
                },
                {
                    "key": "pow_difficulty",
                    "value": "easy",
                    "version": versions["pow_difficulty"],
                },
            ]
        },
    )
    assert response.status_code == 200
    return auth_headers


def enable_turnstile(
    client: TestClient, headers: dict[str, str] | None = None
) -> dict[str, str]:
    auth_headers = headers or admin_headers(client)
    settings = client.get("/api/v1/admin/settings", headers=auth_headers).json()
    versions = {item["key"]: item["version"] for item in settings}
    response = client.put(
        "/api/v1/admin/settings",
        headers=auth_headers,
        json={
            "settings": [
                {
                    "key": "anti_bot_mode",
                    "value": "turnstile",
                    "version": versions["anti_bot_mode"],
                },
                {
                    "key": "pow_mode",
                    "value": "pbkdf2_sha256",
                    "version": versions["pow_mode"],
                },
                {
                    "key": "pow_difficulty",
                    "value": "easy",
                    "version": versions["pow_difficulty"],
                },
                {
                    "key": "turnstile_site_key",
                    "value": "test-site-key",
                    "version": versions["turnstile_site_key"],
                },
                {
                    "key": "turnstile_secret_key",
                    "value": "test-secret-key",
                    "version": versions["turnstile_secret_key"],
                },
            ]
        },
    )
    assert response.status_code == 200
    return auth_headers


def solve_pow(client: TestClient, operation: str) -> str:
    response = client.get(f"/api/v1/anti-bot/pow?operation={operation}")
    assert response.status_code == 200
    body = response.json()
    data = body["parameters"]["data"]
    assert data["operation"] == operation
    assert isinstance(data["id"], str) and len(data["id"]) == 32
    challenge = Challenge.from_dict(body)
    solution = solve_challenge(challenge)
    assert solution is not None
    return Payload(challenge, solution).to_base64()


@pytest.mark.asyncio
@pytest.mark.api
async def test_pow_endpoint_is_enabled_for_all_active_anti_bot_modes(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        assert (
            client.get("/api/v1/anti-bot/pow?operation=create_domain").status_code
            == 404
        )
        admin = enable_pow(client)
        for operation in (
            "captcha",
            "register",
            "login",
            "create_domain",
            "refresh_domain",
        ):
            challenge = client.get(f"/api/v1/anti-bot/pow?operation={operation}")
            assert challenge.status_code == 200
            data = challenge.json()["parameters"]["data"]
            assert data["operation"] == operation
            assert isinstance(data["id"], str) and len(data["id"]) == 32

        enable_turnstile(client, admin)
        turnstile_challenge = client.get("/api/v1/anti-bot/pow?operation=login")
        assert turnstile_challenge.status_code == 200
        assert turnstile_challenge.json()["parameters"]["data"]["operation"] == "login"


@pytest.mark.asyncio
@pytest.mark.api
async def test_create_domain_accepts_matching_pow_header_and_rejects_body_field(
    tmp_path: Path,
) -> None:
    client = await make_client(tmp_path)
    with client:
        headers = user_headers(client, "pow-owner")
        enable_pow(client)
        missing = client.post(
            "/api/v1/domains",
            json={"name": "example.com", "monitor_enabled": False},
            headers=headers,
        )
        assert missing.status_code == 422
        assert missing.json()["code"] == "anti_bot_verification_failed"

        garbage = client.post(
            "/api/v1/domains",
            json={"name": "example.com", "monitor_enabled": False},
            headers={**headers, "X-PoW-Payload": "not-a-payload"},
        )
        assert garbage.status_code == 422
        assert garbage.json()["code"] == "anti_bot_verification_failed"

        # PoW 载荷统一改由 X-PoW-Payload 请求头传参，Body 中不再接受 pow_payload 字段。
        legacy_body = client.post(
            "/api/v1/domains",
            json={
                "name": "example.com",
                "monitor_enabled": False,
                "pow_payload": solve_pow(client, "create_domain"),
            },
            headers=headers,
        )
        assert legacy_body.status_code == 422

        created = client.post(
            "/api/v1/domains",
            json={"name": "example.com", "monitor_enabled": False},
            headers={**headers, "X-PoW-Payload": solve_pow(client, "create_domain")},
        )
        assert created.status_code == 201


@pytest.mark.asyncio
@pytest.mark.api
async def test_refresh_domain_rejects_create_domain_payload(tmp_path: Path) -> None:
    client = await make_client(tmp_path)
    with client:
        headers = user_headers(client, "pow-refresh")
        created = client.post(
            "/api/v1/domains",
            json={"name": "example.net", "monitor_enabled": False},
            headers=headers,
        )
        assert created.status_code == 201
        domain_id = created.json()["domain"]["id"]
        enable_pow(client)

        mismatched = client.post(
            f"/api/v1/domains/{domain_id}/refresh",
            json={"force_refresh": False},
            headers={
                **headers,
                "Idempotency-Key": "refresh-mismatch-1",
                "X-PoW-Payload": solve_pow(client, "create_domain"),
            },
        )
        assert mismatched.status_code == 422
        assert mismatched.json()["code"] == "anti_bot_verification_failed"

        refreshed = client.post(
            f"/api/v1/domains/{domain_id}/refresh",
            json={"force_refresh": False},
            headers={
                **headers,
                "Idempotency-Key": "refresh-ok-1",
                "X-PoW-Payload": solve_pow(client, "refresh_domain"),
            },
        )
        assert refreshed.status_code == 202


@pytest.mark.asyncio
@pytest.mark.api
async def test_expired_pow_payload_is_rejected(tmp_path: Path) -> None:
    from domainsmanager_api.pow import derive_pow_secrets

    client = await make_client(tmp_path)
    with client:
        headers = user_headers(client, "pow-expired")
        enable_pow(client)
        challenge_secret, _ = derive_pow_secrets(SECRET)
        challenge = create_challenge(
            algorithm="PBKDF2/SHA-256",
            cost=1000,
            hmac_secret=challenge_secret,
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
            data={"id": "0" * 32, "operation": "create_domain"},
        )
        solution = solve_challenge(challenge)
        assert solution is not None
        expired = client.post(
            "/api/v1/domains",
            json={"name": "expired.example", "monitor_enabled": False},
            headers={
                **headers,
                "X-PoW-Payload": Payload(challenge, solution).to_base64(),
            },
        )
        assert expired.status_code == 422
        assert expired.json()["code"] == "anti_bot_verification_failed"


@pytest.mark.asyncio
@pytest.mark.api
async def test_turnstile_tokens_require_pow_before_siteverify_and_protect_all_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    verify_calls = 0

    async def siteverify(_client, _url: str, *, data: dict[str, str]):
        nonlocal verify_calls
        verify_calls += 1
        # Turnstile remoteip 为可选参数，反代/CDN 下不应向验证服务传递不准确的直连 IP。
        assert "remoteip" not in data
        action = data["response"].removeprefix("token-")
        return httpx.Response(200, json={"success": True, "action": action})

    monkeypatch.setattr(httpx.AsyncClient, "post", siteverify)
    client = await make_client(tmp_path)
    with client:
        enable_turnstile(client)

        # 未携带或携带非法 X-PoW-Payload 时必须在调用 Cloudflare siteverify 之前直接拒绝。
        without_pow = client.post(
            "/api/v1/auth/login",
            data={
                "username": "pow-admin",
                "password": "123456",
                "turnstile_token": "token-login",
            },
        )
        assert without_pow.status_code == 422
        assert verify_calls == 0

        missing_token = client.post(
            "/api/v1/auth/login",
            data={"username": "pow-admin", "password": "123456"},
            headers={"X-PoW-Payload": solve_pow(client, "login")},
        )
        assert missing_token.status_code == 422
        assert verify_calls == 0

        mismatched = client.post(
            "/api/v1/auth/login",
            data={
                "username": "pow-admin",
                "password": "123456",
                "turnstile_token": "token-register",
            },
            headers={"X-PoW-Payload": solve_pow(client, "login")},
        )
        assert mismatched.status_code == 422
        assert verify_calls == 1

        reg_pow = solve_pow(client, "register")
        registered = client.post(
            "/api/v1/auth/register",
            json={
                "username": "turnstile-owner",
                "password": "123456",
                "turnstile_token": "token-register",
            },
            headers={"X-PoW-Payload": reg_pow},
        )
        assert registered.status_code == 201
        assert verify_calls == 2

        # 重放已消费的 PoW 头不得再次触发 siteverify。
        replayed_reg = client.post(
            "/api/v1/auth/register",
            json={
                "username": "turnstile-owner-2",
                "password": "123456",
                "turnstile_token": "token-register",
            },
            headers={"X-PoW-Payload": reg_pow},
        )
        assert replayed_reg.status_code == 422
        assert verify_calls == 2

        logged_in = client.post(
            "/api/v1/auth/login",
            data={
                "username": "turnstile-owner",
                "password": "123456",
                "turnstile_token": "token-login",
            },
            headers={"X-PoW-Payload": solve_pow(client, "login")},
        )
        assert logged_in.status_code == 200
        headers = {
            "Authorization": f"Bearer {logged_in.json()['tokens']['access_token']}"
        }

        created = client.post(
            "/api/v1/domains",
            json={
                "name": "example.org",
                "monitor_enabled": False,
                "turnstile_token": "token-create_domain",
            },
            headers={**headers, "X-PoW-Payload": solve_pow(client, "create_domain")},
        )
        assert created.status_code == 201

        refreshed = client.post(
            f"/api/v1/domains/{created.json()['domain']['id']}/refresh",
            json={
                "force_refresh": False,
                "turnstile_token": "token-refresh_domain",
            },
            headers={
                **headers,
                "Idempotency-Key": "turnstile-refresh-1",
                "X-PoW-Payload": solve_pow(client, "refresh_domain"),
            },
        )
        assert refreshed.status_code == 202


@pytest.mark.asyncio
@pytest.mark.api
async def test_captcha_issuance_and_tokens_are_protected_by_pow_and_single_use(
    tmp_path: Path,
) -> None:
    import base64
    import hashlib
    import json

    from cryptography.fernet import Fernet

    client = await make_client(tmp_path)
    with client:
        headers = user_headers(client, "replay-owner")
        enable_pow(client)

        # 获取图形验证码前必须通过 PoW 算力速率限制门卫。
        assert client.get("/api/v1/anti-bot/captcha?operation=login").status_code == 422
        assert (
            client.get(
                "/api/v1/anti-bot/captcha?operation=login",
                headers={"X-PoW-Payload": solve_pow(client, "login")},
            ).status_code
            == 422
        )

        captcha_pow = solve_pow(client, "captcha")
        challenge = client.get(
            "/api/v1/anti-bot/captcha?operation=login",
            headers={"X-PoW-Payload": captcha_pow},
        )
        assert challenge.status_code == 200
        # 同一份 captcha PoW 不允许重放。
        assert (
            client.get(
                "/api/v1/anti-bot/captcha?operation=login",
                headers={"X-PoW-Payload": captcha_pow},
            ).status_code
            == 422
        )

        token = challenge.json()["token"]
        fernet = Fernet(
            base64.urlsafe_b64encode(hashlib.sha256(SECRET.encode()).digest())
        )
        answer = json.loads(fernet.decrypt(token.encode()).decode())["a"]

        first_login = client.post(
            "/api/v1/auth/login",
            data={
                "username": "replay-owner",
                "password": "123456",
                "captcha_token": token,
                "captcha_answer": answer,
            },
        )
        assert first_login.status_code == 200

        replayed_login = client.post(
            "/api/v1/auth/login",
            data={
                "username": "replay-owner",
                "password": "123456",
                "captcha_token": token,
                "captcha_answer": answer,
            },
        )
        assert replayed_login.status_code == 422
        assert replayed_login.json()["code"] == "anti_bot_verification_failed"

        pow_payload = solve_pow(client, "create_domain")
        first_create = client.post(
            "/api/v1/domains",
            json={"name": "replay-one.com", "monitor_enabled": False},
            headers={**headers, "X-PoW-Payload": pow_payload},
        )
        assert first_create.status_code == 201

        replayed_create = client.post(
            "/api/v1/domains",
            json={"name": "replay-two.com", "monitor_enabled": False},
            headers={**headers, "X-PoW-Payload": pow_payload},
        )
        assert replayed_create.status_code == 422
        assert replayed_create.json()["code"] == "anti_bot_verification_failed"


@pytest.mark.asyncio
@pytest.mark.api
async def test_pow_mode_disabled_skips_pow_and_preserves_difficulty_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def siteverify(_client, _url: str, *, data: dict[str, str]):
        action = data["response"].removeprefix("token-")
        return httpx.Response(200, json={"success": True, "action": action})

    monkeypatch.setattr(httpx.AsyncClient, "post", siteverify)
    client = await make_client(tmp_path)
    with client:
        owner = user_headers(client, "no-pow-owner")
        admin = admin_headers(client)

        def save_settings(updates: dict[str, object]) -> dict[str, object]:
            current = client.get("/api/v1/admin/settings", headers=admin).json()
            versions = {item["key"]: item["version"] for item in current}
            saved = client.put(
                "/api/v1/admin/settings",
                headers=admin,
                json={
                    "settings": [
                        {"key": key, "value": value, "version": versions[key]}
                        for key, value in updates.items()
                    ]
                },
            )
            assert saved.status_code == 200
            return {item["key"]: item["value"] for item in saved.json()}

        # 先设置难度为 hard，再将 pow_mode 切为 disabled，验证难度值被保留且不被覆盖。
        save_settings(
            {
                "anti_bot_mode": "image_captcha",
                "pow_difficulty": "hard",
                "pow_mode": "disabled",
            }
        )
        all_settings = {
            item["key"]: item["value"]
            for item in client.get("/api/v1/admin/settings", headers=admin).json()
        }
        assert all_settings["pow_mode"] == "disabled"
        assert all_settings["pow_difficulty"] == "hard"

        assert client.get("/api/v1/anti-bot/pow?operation=captcha").status_code == 404
        assert client.get("/api/v1/anti-bot/captcha?operation=login").status_code == 200
        assert (
            client.post(
                "/api/v1/domains",
                json={"name": "nopow-example.com", "monitor_enabled": False},
                headers=owner,
            ).status_code
            == 201
        )

        # Turnstile 模式在 pow_mode=disabled 时不要求 X-PoW-Payload，仍正常校验 Turnstile。
        save_settings(
            {
                "anti_bot_mode": "turnstile",
                "turnstile_site_key": "site-key",
                "turnstile_secret_key": "secret-key",
            }
        )
        logged_in = client.post(
            "/api/v1/auth/login",
            data={
                "username": "no-pow-owner",
                "password": "123456",
                "turnstile_token": "token-login",
            },
        )
        assert logged_in.status_code == 200

        # 切回 pbkdf2_sha256 后，原难度配置仍在且重新强制要求 PoW。
        save_settings({"pow_mode": "pbkdf2_sha256"})
        restored = {
            item["key"]: item["value"]
            for item in client.get("/api/v1/admin/settings", headers=admin).json()
        }
        assert restored["pow_difficulty"] == "hard"
        assert (
            client.post(
                "/api/v1/auth/login",
                data={
                    "username": "no-pow-owner",
                    "password": "123456",
                    "turnstile_token": "token-login",
                },
            ).status_code
            == 422
        )


@pytest.mark.asyncio
@pytest.mark.api
async def test_deterministic_pow_pool_fast_path_refill_fallback_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import base64
    import hashlib
    import json

    client = await make_client(tmp_path)
    with client:
        owner = user_headers(client, "pool-owner")
        admin = admin_headers(client)

        def save_settings(updates: dict[str, object], *, expected_status: int = 200):
            current = client.get("/api/v1/admin/settings", headers=admin).json()
            versions = {item["key"]: item["version"] for item in current}
            response = client.put(
                "/api/v1/admin/settings",
                headers=admin,
                json={
                    "settings": [
                        {"key": key, "value": value, "version": versions[key]}
                        for key, value in updates.items()
                    ]
                },
            )
            assert response.status_code == expected_status
            return response

        # 补充阈值百分比必须位于 0~100，非法值直接拒绝。
        save_settings({"pow_pool_refill_threshold_percent": -1}, expected_status=422)
        save_settings({"pow_pool_refill_threshold_percent": 101}, expected_status=422)

        save_settings(
            {
                "anti_bot_mode": "image_captcha",
                "pow_mode": "pbkdf2_sha256",
                "pow_difficulty": "easy",
                "pow_pool_size": 10,
                "pow_pool_refill_threshold_percent": 60,
            }
        )
        pool = client.app.state.resources.pow_pool
        # 保存设置后后台单任务平滑补充器应自动将池填满至目标容量 10。
        for _ in range(100):
            if pool.size == 10:
                break
            await asyncio.sleep(0.01)
        assert pool.size == 10

        # 从池中下发的挑战带有 Deterministic keyPrefix（16 字节 = 32 hex）和 keySignature。
        issued = client.get("/api/v1/anti-bot/pow?operation=create_domain")
        assert issued.status_code == 200
        issued_body = issued.json()
        params = issued_body["parameters"]
        assert params.get("keySignature")
        assert len(params["keyPrefix"]) == 32
        assert pool.size == 9

        challenge = Challenge.from_dict(issued_body)
        solution = solve_challenge(challenge)
        assert solution is not None
        valid_payload = Payload(challenge, solution).to_base64()

        # 篡改派生键应被 keySignature 快路径拒绝。
        tampered_dict = json.loads(base64.b64decode(valid_payload).decode())
        tampered_dict["solution"]["derivedKey"] = "00" * 32
        tampered_payload = base64.b64encode(json.dumps(tampered_dict).encode()).decode()
        assert (
            client.post(
                "/api/v1/domains",
                json={"name": "tampered-pow.com", "monitor_enabled": False},
                headers={**owner, "X-PoW-Payload": tampered_payload},
            ).status_code
            == 422
        )

        # 验证快路径校验期间绝不调用 hashlib.pbkdf2_hmac（纯 HMAC 验签，零 PBKDF2）。
        original_pbkdf2 = hashlib.pbkdf2_hmac

        def forbid_pbkdf2(*_args, **_kwargs):
            raise AssertionError("fast-path verify must not invoke PBKDF2")

        monkeypatch.setattr(hashlib, "pbkdf2_hmac", forbid_pbkdf2)
        created = client.post(
            "/api/v1/domains",
            json={"name": "fastpath-pow.com", "monitor_enabled": False},
            headers={**owner, "X-PoW-Payload": valid_payload},
        )
        assert created.status_code == 201
        monkeypatch.setattr(hashlib, "pbkdf2_hmac", original_pbkdf2)

        # 模拟池被抽空：记录 WARNING 告警并回退到非确定性挑战（无 keySignature），仍可正常校验通过。
        import domainsmanager_api.pow as pow_module

        warnings_logged: list[str] = []
        original_warning = pow_module.logger.warning

        def capture_warning(msg: str, *args: object, **kwargs: object) -> None:
            warnings_logged.append(msg % args if args else msg)
            original_warning(msg, *args, **kwargs)

        monkeypatch.setattr(pow_module.logger, "warning", capture_warning)
        pool._items.clear()
        pool._last_empty_warning_at = 0.0
        fallback_issued = client.get("/api/v1/anti-bot/pow?operation=create_domain")
        assert fallback_issued.status_code == 200
        fallback_body = fallback_issued.json()
        assert not fallback_body["parameters"].get("keySignature")
        assert any(
            "PoW pre-generation pool is empty" in message for message in warnings_logged
        )
        fallback_challenge = Challenge.from_dict(fallback_body)
        fallback_solution = solve_challenge(fallback_challenge)
        assert fallback_solution is not None
        fallback_created = client.post(
            "/api/v1/domains",
            json={"name": "fallback-pow.com", "monitor_enabled": False},
            headers={
                **owner,
                "X-PoW-Payload": Payload(
                    fallback_challenge, fallback_solution
                ).to_base64(),
            },
        )
        assert fallback_created.status_code == 201

        # 切换难度或容量设为 0 时立即清理旧库存，避免下发旧难度对象。
        save_settings({"pow_pool_size": 0})
        assert pool.size == 0


@pytest.mark.asyncio
@pytest.mark.api
async def test_pow_and_captcha_reuse_policy_cache_without_per_key_queries(
    tmp_path: Path,
) -> None:
    from sqlalchemy import event

    client = await make_client(tmp_path)
    with client:
        enable_pow(client)
        pow_header = solve_pow(client, "captcha")

        statements: list[str] = []

        def on_before_execute(
            _conn, _cursor, statement: str, _params, _context, _executemany
        ) -> None:
            if "global_setting" in statement:
                statements.append(statement)

        sync_engine = client.app.state.resources.engine.sync_engine
        event.listen(sync_engine, "before_cursor_execute", on_before_execute)
        try:
            # 策略缓存命中窗口内，下发 PoW 与下发图形验证码（含 PoW 校验）均不应触发任何 global_setting 查询。
            assert client.get("/api/v1/anti-bot/pow?operation=login").status_code == 200
            assert (
                client.get(
                    "/api/v1/anti-bot/captcha?operation=login",
                    headers={"X-PoW-Payload": pow_header},
                ).status_code
                == 200
            )
        finally:
            event.remove(sync_engine, "before_cursor_execute", on_before_execute)

        assert statements == []


@pytest.mark.asyncio
@pytest.mark.api
async def test_image_captcha_token_is_consumed_on_wrong_answer(tmp_path: Path) -> None:
    import json

    from domainsmanager_api.anti_bot import _fernet

    client = await make_client(tmp_path)
    with client:
        enable_pow(client)
        pow_header = solve_pow(client, "captcha")
        issued = client.get(
            "/api/v1/anti-bot/captcha?operation=login",
            headers={"X-PoW-Payload": pow_header},
        )
        assert issued.status_code == 200
        token = issued.json()["token"]
        fake_req = type("Req", (), {"app": client.app})()
        answer = json.loads(_fernet(fake_req).decrypt(token.encode()).decode())["a"]  # type: ignore[arg-type]

        wrong = client.post(
            "/api/v1/auth/login",
            data={
                "username": "pow-admin",
                "password": "123456",
                "captcha_token": token,
                "captcha_answer": "WRONG",
            },
        )
        assert wrong.status_code == 422

        # 同一令牌答错一次后已作废，即使随后提交正确答案也必须被拒绝。
        replayed = client.post(
            "/api/v1/auth/login",
            data={
                "username": "pow-admin",
                "password": "123456",
                "captcha_token": token,
                "captcha_answer": answer,
            },
        )
        assert replayed.status_code == 422


@pytest.mark.asyncio
@pytest.mark.api
async def test_pow_works_independently_when_anti_bot_mode_is_disabled(
    tmp_path: Path,
) -> None:
    """PoW 作为独立速率限制层，在 anti_bot_mode=disabled 时仍生效，且逃生入口豁免 PoW。"""
    client = await make_client(tmp_path)
    with client:
        admin = admin_headers(client)
        # 默认情况下 anti_bot_mode 与 pow_mode 均为 disabled，PoW 接口返回 404。
        assert client.get("/api/v1/anti-bot/pow?operation=login").status_code == 404

        settings = client.get("/api/v1/admin/settings", headers=admin).json()
        versions = {item["key"]: item["version"] for item in settings}
        saved = client.put(
            "/api/v1/admin/settings",
            headers=admin,
            json={
                "settings": [
                    {
                        "key": "pow_mode",
                        "value": "pbkdf2_sha256",
                        "version": versions["pow_mode"],
                    },
                    {
                        "key": "pow_difficulty",
                        "value": "easy",
                        "version": versions["pow_difficulty"],
                    },
                ]
            },
        )
        assert saved.status_code == 200

        # 关闭人机验证时，仅开启 PoW 仍开放挑战接口并强制校验登录/注册/新增/刷新域名。
        assert client.get("/api/v1/anti-bot/pow?operation=login").status_code == 200
        assert (
            client.post(
                "/api/v1/auth/login",
                data={"username": "pow-admin", "password": "123456"},
            ).status_code
            == 422
        )
        login_ok = client.post(
            "/api/v1/auth/login",
            data={"username": "pow-admin", "password": "123456"},
            headers={"X-PoW-Payload": solve_pow(client, "login")},
        )
        assert login_ok.status_code == 200
        member_headers = {
            "Authorization": f"Bearer {login_ok.json()['tokens']['access_token']}"
        }
        assert (
            client.post(
                "/api/v1/auth/register",
                json={"username": "pow-only-reg", "password": "password123"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/auth/register",
                json={"username": "pow-only-reg", "password": "password123"},
                headers={"X-PoW-Payload": solve_pow(client, "register")},
            ).status_code
            == 201
        )
        assert (
            client.post(
                "/api/v1/domains",
                json={"name": "pow-only.com", "monitor_enabled": False},
                headers=member_headers,
            ).status_code
            == 422
        )
        created = client.post(
            "/api/v1/domains",
            json={"name": "pow-only.com", "monitor_enabled": False},
            headers={
                **member_headers,
                "X-PoW-Payload": solve_pow(client, "create_domain"),
            },
        )
        assert created.status_code == 201
        domain_id = created.json()["domain"]["id"]
        assert (
            client.post(
                f"/api/v1/domains/{domain_id}/refresh",
                json={"force_refresh": False},
                headers={**member_headers, "Idempotency-Key": "pow-only-refresh-1"},
            ).status_code
            == 422
        )
        refreshed = client.post(
            f"/api/v1/domains/{domain_id}/refresh",
            json={"force_refresh": False},
            headers={
                **member_headers,
                "Idempotency-Key": "pow-only-refresh-2",
                "X-PoW-Payload": solve_pow(client, "refresh_domain"),
            },
        )
        assert refreshed.status_code == 202

        # 管理员逃生入口仍豁免 PoW 校验。
        escape = client.put(
            "/api/v1/admin/settings/anti-bot-escape",
            headers=admin,
            json={
                "target_user_id": login_ok.json()["user"]["id"],
                "regenerate": True,
            },
        )
        assert escape.status_code == 200
        escape_token = escape.json()["path"].rsplit("/", 1)[-1]
        escaped_login = client.post(
            "/api/v1/auth/login",
            data={
                "username": "pow-admin",
                "password": "123456",
                "escape_token": escape_token,
            },
        )
        assert escaped_login.status_code == 200


@pytest.mark.asyncio
@pytest.mark.api
async def test_login_auto_enables_image_captcha_after_more_than_five_failures(
    tmp_path: Path,
) -> None:
    import base64
    import hashlib
    import json

    from cryptography.fernet import Fernet

    client = await make_client(tmp_path)
    with client:
        # 默认处于无匿名 IP 限流且 anti_bot_mode=disabled，连续 5 次登录失败不触发图形验证码。
        for _ in range(5):
            failed = client.post(
                "/api/v1/auth/login",
                data={"username": "pow-admin", "password": "wrong-password"},
            )
            assert failed.status_code == 401
            assert failed.headers.get("X-Captcha-Required") is None

        # 第 6 次失败（> 5 次）在响应头标记需要图形验证码。
        sixth = client.post(
            "/api/v1/auth/login",
            data={"username": "pow-admin", "password": "wrong-password"},
        )
        assert sixth.status_code == 401
        assert sixth.headers.get("X-Captcha-Required") == "true"

        # 后续未带图形验证码提交必须被拒绝并返回 captcha_required。
        blocked = client.post(
            "/api/v1/auth/login",
            data={"username": "pow-admin", "password": "123456"},
        )
        assert blocked.status_code == 422
        assert blocked.json()["code"] == "captcha_required"
        assert blocked.headers.get("X-Captcha-Required") == "true"

        # 该降级模式下允许按需获取登录图形验证码，但注册验证码仍保持 404。
        assert (
            client.get("/api/v1/anti-bot/captcha?operation=register").status_code == 404
        )
        challenge = client.get("/api/v1/anti-bot/captcha?operation=login")
        assert challenge.status_code == 200
        token = challenge.json()["token"]
        fernet = Fernet(
            base64.urlsafe_b64encode(hashlib.sha256(SECRET.encode()).digest())
        )
        answer = json.loads(fernet.decrypt(token.encode()).decode())["a"]

        # 携带正确验证码与密码登录成功，并清空该用户的连续失败计数。
        ok = client.post(
            "/api/v1/auth/login",
            data={
                "username": "pow-admin",
                "password": "123456",
                "captcha_token": token,
                "captcha_answer": answer,
            },
        )
        assert ok.status_code == 200

        # 重置后再次输错 1 次密码不应要求验证码。
        after_reset = client.post(
            "/api/v1/auth/login",
            data={"username": "pow-admin", "password": "wrong-password"},
        )
        assert after_reset.status_code == 401
        assert after_reset.headers.get("X-Captcha-Required") is None

        # 开启匿名 IP 限流后，不启用上述自动图形验证码降级，且登录验证码端点恢复 404。
        admin_headers = {
            "Authorization": f"Bearer {ok.json()['tokens']['access_token']}"
        }
        settings_rows = client.get(
            "/api/v1/admin/settings", headers=admin_headers
        ).json()
        ip_ver = next(
            row["version"]
            for row in settings_rows
            if row["key"] == "anonymous_ip_rate_limit_enabled"
        )
        assert (
            client.put(
                "/api/v1/admin/settings/anonymous_ip_rate_limit_enabled",
                headers={**admin_headers, "If-Match": str(ip_ver)},
                json={"value": True},
            ).status_code
            == 200
        )
        assert client.get("/api/v1/anti-bot/captcha?operation=login").status_code == 404
