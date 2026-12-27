"""算力速率限制（Proof-of-Work）模块。

与用户速率限制、匿名接口 IP 速率限制并列，作为不依赖客户端 IP 的前置算力门卫：
- 保护高成本反机器人入口（图形验证码下发、Cloudflare Turnstile 校验请求）；
- 在图形验证码模式下继续承担新增/刷新域名的无感算力校验。
- 统一通过 `X-PoW-Payload` 请求头传参，并以 HMAC + 128-bit ID + 过期时间戳 + 一次性消费防重放。
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from altcha import Payload, create_challenge, verify_solution
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_api.dependencies import get_session
from domainsmanager_api.global_setting_registry import GLOBAL_SETTING_BY_KEY
from domainsmanager_api.rate_limit import enforce_anonymous_ip_rate_limit
from domainsmanager_persistence.models import GlobalSetting

POW_HEADER_NAME = "X-PoW-Payload"
PowOperation = Literal[
    "captcha", "register", "login", "create_domain", "refresh_domain"
]

router = APIRouter(prefix="/anti-bot", tags=["Rate limit"])
_COSTS = {"easy": 1_000, "medium": 5_000, "hard": 15_000}
_CHALLENGE_TTL_SECONDS = 300
_MAX_POW_HEADER_LENGTH = 4096


def _reject_pow() -> None:
    raise HTTPException(
        422,
        detail={
            "code": "anti_bot_verification_failed",
            "message": "Anti-bot verification failed",
        },
    )


async def _load_pow_settings(
    session: AsyncSession, request: Request
) -> tuple[str, str, str]:
    keys = ("anti_bot_mode", "pow_mode", "pow_difficulty")
    values: dict[str, str] = {}
    for key in keys:
        row = await session.get(GlobalSetting, key)
        if row is None:
            values[key] = str(
                GLOBAL_SETTING_BY_KEY[key].default(request.app.state.settings)
            )
        else:
            values[key] = str(row.value)
    return values["anti_bot_mode"], values["pow_mode"], values["pow_difficulty"]


@router.get("/pow", operation_id="getPowChallenge")
async def issue_pow_challenge(
    operation: PowOperation,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict:
    """下发绑定操作类型与 128-bit 随机 ID 的 ALTCHA 工作量证明挑战。"""
    await enforce_anonymous_ip_rate_limit(request, "anti_bot:pow:ip", "normal")
    anti_bot_mode, pow_mode, pow_difficulty = await _load_pow_settings(session, request)
    if anti_bot_mode == "disabled" or pow_mode == "disabled":
        raise HTTPException(404)
    cost = _COSTS.get(pow_difficulty, _COSTS["medium"])
    challenge = create_challenge(
        algorithm="PBKDF2/SHA-256",
        cost=cost,
        hmac_secret=request.app.state.settings.jwt_secret_key.get_secret_value(),
        expires_at=datetime.now(UTC) + timedelta(seconds=_CHALLENGE_TTL_SECONDS),
        # 显式写入 128-bit 随机 ID 与操作名，配合 HMAC 签名、过期时间及一次性消费实现防重放与操作隔离。
        data={"id": secrets.token_hex(16), "operation": operation},
    )
    return challenge.to_dict()


async def verify_pow(
    request: Request, session: AsyncSession, operation: PowOperation
) -> None:
    """校验请求头中的 `X-PoW-Payload`，确保解合法、操作匹配且仅可消费一次。"""
    _, pow_mode, _ = await _load_pow_settings(session, request)
    if pow_mode == "disabled":
        return
    pow_payload = (request.headers.get(POW_HEADER_NAME) or "").strip()
    if not pow_payload or len(pow_payload) > _MAX_POW_HEADER_LENGTH:
        _reject_pow()
    secret = request.app.state.settings.jwt_secret_key.get_secret_value()
    # PBKDF2 验算属于 CPU 密集型操作，放入工作线程执行避免阻塞事件循环。
    result = await asyncio.to_thread(verify_solution, pow_payload, secret)
    if not result.verified:
        _reject_pow()
    try:
        payload = Payload.from_base64(pow_payload)
        data = payload.challenge.parameters.data or {}
        if data.get("operation") != operation:
            _reject_pow()
        challenge_id = data.get("id")
        if not isinstance(challenge_id, str) or not challenge_id:
            _reject_pow()
    except (ValueError, KeyError, TypeError):
        _reject_pow()
        return

    expires_at_dt = getattr(payload.challenge.parameters, "expires_at", None)
    if isinstance(expires_at_dt, datetime):
        ttl_seconds = max(
            1, int((expires_at_dt - datetime.now(UTC)).total_seconds()) + 5
        )
    else:
        ttl_seconds = _CHALLENGE_TTL_SECONDS
    rate_limiter = request.app.state.resources.rate_limiter
    if not await rate_limiter.consume_once("pow", challenge_id, ttl_seconds):
        _reject_pow()
