"""反机器人验证模块：并列提供图形验证码与 Cloudflare Turnstile 两种策略。

前置算力速率限制（PoW）已独立归属 `domainsmanager_api.pow`，本模块在图形验证码下发、
Turnstile 校验请求以及图形验证码模式的域名操作中调用 `verify_pow` 作为前置门卫或无感验证。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

import httpx
from captcha.image import ImageCaptcha
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request
from PIL import Image
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_api.dependencies import get_session
from domainsmanager_api.global_setting_registry import GLOBAL_SETTING_BY_KEY
from domainsmanager_api.pow import verify_pow
from domainsmanager_api.rate_limit import enforce_anonymous_ip_rate_limit
from domainsmanager_persistence.models import GlobalSetting

Operation = Literal["register", "login", "create_domain", "refresh_domain"]
router = APIRouter(prefix="/anti-bot", tags=["Anti-bot"])
_CHALLENGE_TTL_SECONDS = 300
_MAX_TURNSTILE_TOKEN_LENGTH = 4096


class CaptchaChallenge(BaseModel):
    operation: Operation
    image: str
    token: str


def _fernet(request: Request) -> Fernet:
    secret = request.app.state.settings.jwt_secret_key.get_secret_value()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def _render_captcha_png(
    answer: str, *, rotate: bool, offset: bool, warp: bool
) -> bytes:
    """在工作线程中渲染验证码图片，避免同步 PIL 图像变换阻塞 asyncio 事件循环。"""
    image = ImageCaptcha(width=180, height=60).generate_image(answer)
    if rotate:
        image = image.rotate(secrets.randbelow(15) - 7, fillcolor="white")
    if offset:
        image = image.transform(
            image.size,
            Image.Transform.AFFINE,
            (1, 0, secrets.randbelow(9) - 4, 0, 1, secrets.randbelow(7) - 3),
            fillcolor="white",
        )
    if warp:
        image = image.transform(
            image.size,
            Image.Transform.PERSPECTIVE,
            (1, 0.04, 0, 0.02, 1, 0, 0, 0),
            fillcolor="white",
        )
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


async def config(session: AsyncSession, request: Request) -> dict[str, object]:
    keys = (
        "anti_bot_mode",
        "captcha_rotate",
        "captcha_offset",
        "captcha_warp",
        "turnstile_site_key",
        "turnstile_secret_key",
    )
    rows = {key: await session.get(GlobalSetting, key) for key in keys}
    result: dict[str, object] = {}
    for key in keys:
        row, definition = rows[key], GLOBAL_SETTING_BY_KEY[key]
        if row is None:
            value = definition.default(request.app.state.settings)
        elif definition.kind == "boolean":
            value = row.value == "true"
        else:
            value = row.value
        result[key] = value
    return result


def reject() -> None:
    raise HTTPException(
        422,
        detail={
            "code": "anti_bot_verification_failed",
            "message": "Anti-bot verification failed",
        },
    )


@router.get(
    "/captcha",
    response_model=CaptchaChallenge,
    operation_id="getCaptchaChallenge",
)
async def captcha(
    operation: Operation,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CaptchaChallenge:
    await enforce_anonymous_ip_rate_limit(request, "anti_bot:captcha:ip", "normal")
    settings = await config(session, request)
    if settings["anti_bot_mode"] != "image_captcha" or operation not in {
        "register",
        "login",
    }:
        raise HTTPException(404)
    # 下发图形验证码属于较高 CPU 成本操作，先通过 PoW 算力速率限制门卫再渲染图片。
    await verify_pow(request, session, "captcha")
    answer = "".join(
        secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(5)
    )
    png_bytes = await asyncio.to_thread(
        _render_captcha_png,
        answer,
        rotate=bool(settings["captcha_rotate"]),
        offset=bool(settings["captcha_offset"]),
        warp=bool(settings["captcha_warp"]),
    )
    expires_at = int(
        (datetime.now(UTC) + timedelta(seconds=_CHALLENGE_TTL_SECONDS)).timestamp()
    )
    payload = json.dumps(
        {
            "a": answer,
            "o": operation,
            "e": expires_at,
            "j": secrets.token_urlsafe(16),
        }
    ).encode()
    token = _fernet(request).encrypt(payload).decode()
    return CaptchaChallenge(
        operation=operation,
        image="data:image/png;base64," + base64.b64encode(png_bytes).decode(),
        token=token,
    )


async def verify(
    request: Request,
    session: AsyncSession,
    operation: Operation,
    *,
    captcha_token: str | None = None,
    captcha_answer: str | None = None,
    turnstile_token: str | None = None,
) -> None:
    settings = await config(session, request)
    mode = settings["anti_bot_mode"]
    if mode == "disabled":
        return
    rate_limiter = request.app.state.resources.rate_limiter
    if mode == "image_captcha":
        if operation in {"register", "login"}:
            now_ts = int(datetime.now(UTC).timestamp())
            try:
                data = json.loads(
                    _fernet(request).decrypt((captcha_token or "").encode()).decode()
                )
                expires_at = int(data["e"])
                if (
                    data["o"] != operation
                    or expires_at < now_ts
                    or not secrets.compare_digest(
                        data["a"], (captcha_answer or "").upper()
                    )
                ):
                    reject()
            except (InvalidToken, ValueError, KeyError, TypeError):
                reject()
                return
            # 原子消费单次验证码 jti，防止攻击者解一次验证码在 5 分钟内无限重放。
            replay_key = str(
                data.get("j")
                or hashlib.sha256((captcha_token or "").encode("utf-8")).hexdigest()
            )
            ttl_seconds = max(1, expires_at - now_ts + 5)
            if not await rate_limiter.consume_once("captcha", replay_key, ttl_seconds):
                reject()
        else:
            # 图形验证码模式下，新增与刷新域名继续使用 PoW 作为无感校验方案。
            await verify_pow(request, session, operation)
        return
    # Turnstile 模式下先过 PoW 算力门卫，阻止客户端发海量无效令牌迫使服务端高频请求 Cloudflare siteverify。
    await verify_pow(request, session, operation)
    if (
        not settings["turnstile_secret_key"]
        or not turnstile_token
        or len(turnstile_token) > _MAX_TURNSTILE_TOKEN_LENGTH
    ):
        reject()
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            # Turnstile 的 remoteip 为可选参数；反代/CDN 拓扑下传递不准确的节点 IP 反而会影响校验结果。
            response = await client.post(
                "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                data={
                    "secret": settings["turnstile_secret_key"],
                    "response": turnstile_token,
                },
            )
        result = response.json()
    except (httpx.HTTPError, ValueError, TypeError):
        reject()
        return
    if (
        not isinstance(result, dict)
        or not result.get("success")
        or result.get("action") != operation
    ):
        reject()
