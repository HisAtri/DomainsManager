"""算力速率限制（Proof-of-Work）模块。

与用户速率限制、匿名接口 IP 速率限制并列，作为不依赖客户端 IP 的前置算力门卫：
- 采用 Deterministic 预生成池：后台通过 OpenSSL 驱动的 `hashlib.pbkdf2_hmac` 批量预生成
  `(salt, nonce, key_prefix, key_signature)` 并常驻内存（不绑定时间戳与操作名，永久有效）；
- 下发时 `pop()` 合并过期时间戳与 128-bit 随机 ID 后做整包 HMAC 签名；
- 校验端走 `altcha` v2 快路径（仅需时间戳校验 + 两次 HMAC 验签 + 一次性防重放，零 PBKDF2 运算）；
- 池被抽空或容量设为 0 时，发出节流 WARNING 日志并自动回退到传统非确定性模式（下发零 PBKDF2、校验走工作线程）。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import struct
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Literal

from altcha import ChallengeParameters, Payload, create_challenge, verify_solution
from altcha.v2 import _sign_challenge_v2
from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_api.global_setting_registry import GLOBAL_SETTING_BY_KEY
from domainsmanager_api.rate_limit import enforce_anonymous_ip_rate_limit
from domainsmanager_persistence.models import GlobalSetting

logger = logging.getLogger("domainsmanager.pow")

POW_HEADER_NAME = "X-PoW-Payload"
PowOperation = Literal[
    "captcha", "register", "login", "create_domain", "refresh_domain"
]

router = APIRouter(prefix="/anti-bot", tags=["Rate limit"])

_ALGORITHM = "PBKDF2/SHA-256"
_KEY_LENGTH = 32
_KEY_PREFIX_LENGTH = 16
_CHALLENGE_TTL_SECONDS = 300
_MAX_POW_HEADER_LENGTH = 4096

# Deterministic 预生成参数：服务端每条仅跑 1 次固定低 cost（OpenSSL C 实现 < 0.1ms），
# 客户端求解工作量由 cost × counter 上界共同控制，同时消除几何分布长尾卡顿。
_DETERMINISTIC_PROFILES: dict[str, tuple[int, int]] = {
    "easy": (1_000, 150),
    "medium": (1_000, 600),
    "hard": (1_000, 1_800),
}
# 池空或禁用预生成时的实时回退参数（下发 0 PBKDF2，校验在工作线程走 altcha 4b 慢路径）。
_FALLBACK_COSTS: dict[str, int] = {"easy": 1_000, "medium": 5_000, "hard": 15_000}

_REFILL_BATCH_SIZE = 64
_REFILL_YIELD_SECONDS = 0.01
_EMPTY_WARNING_INTERVAL_SECONDS = 60.0


def derive_pow_secrets(master_secret: str) -> tuple[bytes, bytes]:
    """从现有主密钥域隔离派生整包签名密钥与派生键签名密钥，不新增 .env 配置项。"""
    master = master_secret.encode("utf-8")
    challenge_secret = hmac.new(
        master, b"domainsmanager:pow:challenge:v2", hashlib.sha256
    ).digest()
    key_secret = hmac.new(master, b"domainsmanager:pow:key:v2", hashlib.sha256).digest()
    return challenge_secret, key_secret


@dataclass(frozen=True, slots=True)
class _PreparedChallenge:
    """常驻内存池的预生成挑战骨架（不含 counter、derived_key、时间戳与 operation）。"""

    algorithm: str
    cost: int
    key_length: int
    salt: str
    nonce: str
    key_prefix: str
    key_signature: str


def _generate_prepared_batch(
    count: int,
    *,
    cost: int,
    max_counter: int,
    key_hmac_secret: bytes,
) -> list[_PreparedChallenge]:
    """在工作线程中批量生成 Deterministic 挑战（hashlib.pbkdf2_hmac 底层走 OpenSSL 且释放 GIL）。"""
    items: list[_PreparedChallenge] = []
    for _ in range(count):
        nonce_bytes = secrets.token_bytes(16)
        salt_bytes = secrets.token_bytes(16)
        counter = secrets.randbelow(max_counter)
        password = nonce_bytes + struct.pack(">I", counter)
        derived_key = hashlib.pbkdf2_hmac(
            "sha256", password, salt_bytes, cost, dklen=_KEY_LENGTH
        )
        key_prefix = derived_key[:_KEY_PREFIX_LENGTH].hex()
        key_signature = hmac.new(
            key_hmac_secret, derived_key, hashlib.sha256
        ).hexdigest()
        items.append(
            _PreparedChallenge(
                algorithm=_ALGORITHM,
                cost=cost,
                key_length=_KEY_LENGTH,
                salt=salt_bytes.hex(),
                nonce=nonce_bytes.hex(),
                key_prefix=key_prefix,
                key_signature=key_signature,
            )
        )
    return items


class DeterministicPowPool:
    """进程内 Deterministic PoW 预生成池与受控后台平滑补充器。"""

    def __init__(self, master_secret: str) -> None:
        self._challenge_secret, self._key_secret = derive_pow_secrets(master_secret)
        self._items: deque[_PreparedChallenge] = deque()
        self._enabled = False
        self._difficulty = "medium"
        self._pool_size = 1000
        self._refill_threshold_percent = 60
        self._generation = 0
        self._refill_task: asyncio.Task[None] | None = None
        self._last_empty_warning_at = 0.0

    @property
    def challenge_secret(self) -> bytes:
        return self._challenge_secret

    @property
    def key_secret(self) -> bytes:
        return self._key_secret

    @property
    def size(self) -> int:
        return len(self._items)

    @property
    def refill_threshold_count(self) -> int:
        return int(self._pool_size * self._refill_threshold_percent / 100)

    def configure(
        self,
        *,
        enabled: bool,
        difficulty: str,
        pool_size: int,
        refill_threshold_percent: int,
    ) -> None:
        """同步运行时配置；难度变更或关闭时立即清空旧库存，防止下发过期难度挑战。"""
        normalized_difficulty = (
            difficulty if difficulty in _DETERMINISTIC_PROFILES else "medium"
        )
        normalized_size = max(0, pool_size)
        normalized_percent = min(100, max(0, refill_threshold_percent))

        difficulty_changed = normalized_difficulty != self._difficulty
        self._enabled = enabled
        self._difficulty = normalized_difficulty
        self._pool_size = normalized_size
        self._refill_threshold_percent = normalized_percent

        if not enabled or normalized_size == 0:
            self._generation += 1
            self._items.clear()
            self._cancel_refill()
            return

        if difficulty_changed:
            self._generation += 1
            self._items.clear()
            self._cancel_refill()

        while len(self._items) > self._pool_size:
            self._items.pop()

        if len(self._items) <= self.refill_threshold_count:
            self._schedule_refill()

    def pop_or_none(self) -> _PreparedChallenge | None:
        """弹出一条预生成挑战；池空时节流告警并触发后台补充，调用方自动回退到实时校验模式。"""
        if not self._enabled or self._pool_size <= 0:
            return None
        if self._items:
            item = self._items.popleft()
            if len(self._items) <= self.refill_threshold_count:
                self._schedule_refill()
            return item

        now = monotonic()
        if now - self._last_empty_warning_at >= _EMPTY_WARNING_INTERVAL_SECONDS:
            self._last_empty_warning_at = now
            logger.warning(
                "PoW pre-generation pool is empty (pool_size=%d, refill_threshold=%d%%); "
                "temporarily falling back to on-demand verification. Check pool sizing/threshold "
                "or investigate abnormal traffic.",
                self._pool_size,
                self._refill_threshold_percent,
            )
        self._schedule_refill()
        return None

    def _schedule_refill(self) -> None:
        if not self._enabled or self._pool_size <= 0:
            return
        if self._refill_task is not None and not self._refill_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        generation = self._generation
        self._refill_task = loop.create_task(
            self._run_refill(generation), name="pow-pool-refill"
        )

    def _cancel_refill(self) -> None:
        if self._refill_task is not None and not self._refill_task.done():
            self._refill_task.cancel()
        self._refill_task = None

    async def _run_refill(self, expected_generation: int) -> None:
        """单任务小批量平滑补池，避免受攻击池被抽干时占满全机 CPU。"""
        try:
            while self._generation == expected_generation and self._enabled:
                missing = self._pool_size - len(self._items)
                if missing <= 0:
                    return
                cost, max_counter = _DETERMINISTIC_PROFILES[self._difficulty]
                batch_size = min(_REFILL_BATCH_SIZE, missing)
                generated = await asyncio.to_thread(
                    _generate_prepared_batch,
                    batch_size,
                    cost=cost,
                    max_counter=max_counter,
                    key_hmac_secret=self._key_secret,
                )
                if self._generation != expected_generation or not self._enabled:
                    return
                space_left = self._pool_size - len(self._items)
                if space_left > 0:
                    self._items.extend(generated[:space_left])
                if len(self._items) >= self._pool_size:
                    return
                await asyncio.sleep(_REFILL_YIELD_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("PoW pool refill batch failed", exc_info=True)

    async def close(self) -> None:
        self._generation += 1
        self._enabled = False
        task = self._refill_task
        self._refill_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._items.clear()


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
) -> tuple[str, str, str, int, int]:
    keys = (
        "anti_bot_mode",
        "pow_mode",
        "pow_difficulty",
        "pow_pool_size",
        "pow_pool_refill_threshold_percent",
    )
    values: dict[str, object] = {}
    for key in keys:
        row = await session.get(GlobalSetting, key)
        definition = GLOBAL_SETTING_BY_KEY[key]
        if row is None:
            values[key] = definition.default(request.app.state.settings)
        elif definition.kind == "integer":
            values[key] = int(row.value)
        else:
            values[key] = str(row.value)
    return (
        str(values["anti_bot_mode"]),
        str(values["pow_mode"]),
        str(values["pow_difficulty"]),
        int(values["pow_pool_size"]),
        int(values["pow_pool_refill_threshold_percent"]),
    )


@router.get("/pow", operation_id="getPowChallenge")
async def issue_pow_challenge(
    operation: PowOperation,
    request: Request,
) -> dict:
    """下发绑定操作类型与 128-bit 随机 ID 的 ALTCHA 工作量证明挑战。"""
    await enforce_anonymous_ip_rate_limit(request, "anti_bot:pow:ip", "normal")
    async with request.app.state.resources.sessions() as session:
        (
            anti_bot_mode,
            pow_mode,
            pow_difficulty,
            pool_size,
            refill_percent,
        ) = await _load_pow_settings(session, request)
    if anti_bot_mode == "disabled" or pow_mode == "disabled":
        raise HTTPException(404)

    pool: DeterministicPowPool = request.app.state.resources.pow_pool
    pool.configure(
        enabled=True,
        difficulty=pow_difficulty,
        pool_size=pool_size,
        refill_threshold_percent=refill_percent,
    )
    expires_at = datetime.now(UTC) + timedelta(seconds=_CHALLENGE_TTL_SECONDS)
    # 显式写入 128-bit 随机 ID 与操作名，配合 HMAC 签名、过期时间及一次性消费实现防重放与操作隔离。
    metadata = {"id": secrets.token_hex(16), "operation": operation}

    prepared = pool.pop_or_none()
    if prepared is not None:
        parameters = ChallengeParameters(
            algorithm=prepared.algorithm,
            nonce=prepared.nonce,
            salt=prepared.salt,
            cost=prepared.cost,
            key_length=prepared.key_length,
            key_prefix=prepared.key_prefix,
            key_signature=prepared.key_signature,
            expires_at=int(expires_at.timestamp()),
            data=metadata,
        )
        challenge = _sign_challenge_v2(
            "SHA-256", parameters, None, pool.challenge_secret
        )
        return challenge.to_dict()

    # 池空或禁用预生成时回退到非确定性挑战（下发 0 PBKDF2，校验自动走工作线程慢路径）。
    fallback_cost = _FALLBACK_COSTS.get(pow_difficulty, _FALLBACK_COSTS["medium"])
    challenge = create_challenge(
        algorithm=_ALGORITHM,
        cost=fallback_cost,
        hmac_secret=pool.challenge_secret,
        expires_at=expires_at,
        data=metadata,
    )
    return challenge.to_dict()


async def verify_pow(
    request: Request, session: AsyncSession, operation: PowOperation
) -> None:
    """校验请求头中的 `X-PoW-Payload`，优先走 Deterministic 快路径（纯 HMAC 验签）。"""
    _, pow_mode, _, _, _ = await _load_pow_settings(session, request)
    if pow_mode == "disabled":
        return
    pow_payload = (request.headers.get(POW_HEADER_NAME) or "").strip()
    if not pow_payload or len(pow_payload) > _MAX_POW_HEADER_LENGTH:
        _reject_pow()
    try:
        payload = Payload.from_base64(pow_payload)
    except (ValueError, KeyError, TypeError):
        _reject_pow()
        return

    pool: DeterministicPowPool = request.app.state.resources.pow_pool
    if payload.challenge.parameters.key_signature:
        # Deterministic 快路径：仅检查时间戳、整包 HMAC 签名与派生键 HMAC 签名（微秒级，零 PBKDF2）。
        result = verify_solution(
            payload,
            pool.challenge_secret,
            hmac_key_secret=pool.key_secret,
        )
    else:
        # 池空回退慢路径：PBKDF2 验算放进工作线程，避免阻塞事件循环。
        result = await asyncio.to_thread(
            verify_solution, payload, pool.challenge_secret
        )

    if not result.verified:
        _reject_pow()

    data = payload.challenge.parameters.data or {}
    if data.get("operation") != operation:
        _reject_pow()
    challenge_id = data.get("id")
    if not isinstance(challenge_id, str) or not challenge_id:
        _reject_pow()

    expires_at_raw = getattr(payload.challenge.parameters, "expires_at", None)
    if isinstance(expires_at_raw, (int, float)) and expires_at_raw > 0:
        ttl_seconds = max(1, int(expires_at_raw - datetime.now(UTC).timestamp()) + 5)
    elif isinstance(expires_at_raw, datetime):
        ttl_seconds = max(
            1, int((expires_at_raw - datetime.now(UTC)).total_seconds()) + 5
        )
    else:
        ttl_seconds = _CHALLENGE_TTL_SECONDS

    rate_limiter = request.app.state.resources.rate_limiter
    if not await rate_limiter.consume_once("pow", challenge_id, ttl_seconds):
        _reject_pow()
