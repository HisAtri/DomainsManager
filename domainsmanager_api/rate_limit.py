from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from hashlib import sha256
from ipaddress import ip_address
from threading import Lock
from time import monotonic
from typing import Protocol

from fastapi import HTTPException, Request

from domainsmanager_api.runtime_policies import RuntimePolicies
from domainsmanager_api.settings import Settings

logger = logging.getLogger("domainsmanager.rate_limit")
_MISSING_IP_WARNING_INTERVAL_SECONDS = 60.0
_missing_ip_warning_lock = Lock()
_last_missing_ip_warning_at = float("-inf")


class RateLimitConfigurationError(ValueError):
    pass


class RateLimitBackendUnavailableError(RuntimeError):
    """限流后端（如 Redis）在运行期不可用时抛出，交由统一错误边界映射为 503。"""


class RateLimitStore(Protocol):
    async def consume(
        self, subject: str, policy: str, revision: str, quota: int, window_seconds: int
    ) -> tuple[bool, int]: ...

    async def consume_once(
        self, namespace: str, token_key: str, ttl_seconds: int
    ) -> bool: ...

    async def get_counter(self, namespace: str, key: str) -> int: ...

    async def increment_counter(
        self, namespace: str, key: str, ttl_seconds: int
    ) -> int: ...

    async def reset_counter(self, namespace: str, key: str) -> None: ...

    async def start(self) -> None: ...

    async def is_ready(self) -> bool: ...

    async def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class RateLimitPolicy:
    name: str
    quota: int
    window_seconds: int


class _DoubleWindowReplayBucket:
    """无 Redis 轻量部署下的双时间窗口防重放集合。

    按挑战有效期 window_seconds 维护 current / previous 两个集合：
    每次经过 window_seconds 直接 O(1) 轮换丢弃过期旧集合，避免全表扫描，
    并确保每条记录至少保留 window_seconds、至多保留 2 * window_seconds。
    """

    __slots__ = ("current", "max_entries", "previous", "rotated_at", "window_seconds")

    def __init__(
        self, window_seconds: int, now: float, *, max_entries: int = 100_000
    ) -> None:
        self.window_seconds = max(1, window_seconds)
        self.max_entries = max(1, max_entries)
        self.rotated_at = now
        self.current: set[bytes | str] = set()
        self.previous: set[bytes | str] = set()

    def consume(self, token_key: str, ttl_seconds: int, now: float) -> bool:
        self.window_seconds = max(self.window_seconds, ttl_seconds)
        elapsed = now - self.rotated_at
        if elapsed >= 2 * self.window_seconds:
            self.previous.clear()
            self.current.clear()
            self.rotated_at = now
        elif elapsed >= self.window_seconds:
            self.previous = self.current
            self.current = set()
            self.rotated_at = now
        compact_key = _compact_replay_key(token_key)
        if compact_key in self.current or compact_key in self.previous:
            return False
        if len(self.current) >= self.max_entries:
            # 防止极端 PoW/验证码洪泛导致内存无界增长：满桶时主动轮换淘汰最旧窗口集合。
            self.previous = self.current
            self.current = set()
            self.rotated_at = now
        self.current.add(compact_key)
        return True


def _compact_replay_key(token_key: str) -> bytes | str:
    # 128-bit hex 挑战 ID（32 字符）转为 16 字节 bytes 存储，降低内存占用。
    if len(token_key) == 32:
        try:
            return bytes.fromhex(token_key)
        except ValueError:
            return token_key
    return token_key


class MemoryRateLimitStore:
    def __init__(self, *, max_entries: int = 100_000) -> None:
        # 每个键各自记录窗口长度，避免短窗口策略清理时误把长窗口计数提前淘汰；
        # 施加条目上限防止匿名接口被随机用户名/Cookie 洪泛导致 OOM。
        self._windows: dict[tuple[str, str, str], tuple[float, int, int]] = {}
        self._replay_buckets: dict[str, _DoubleWindowReplayBucket] = {}
        self._counters: dict[tuple[str, str], tuple[float, int]] = {}
        self._max_entries = max(1, max_entries)
        self._last_cleanup = monotonic()
        self._lock = Lock()

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def _prune_expired(self, now: float) -> None:
        self._windows = {
            item_key: item
            for item_key, item in self._windows.items()
            if now - item[0] < item[2]
        }
        self._counters = {
            item_key: item for item_key, item in self._counters.items() if item[0] > now
        }
        self._last_cleanup = now

    async def consume(
        self, subject: str, policy: str, revision: str, quota: int, window_seconds: int
    ) -> tuple[bool, int]:
        now = monotonic()
        key = (subject, policy, revision)
        with self._lock:
            if now - self._last_cleanup >= 60.0:
                self._prune_expired(now)
            started_at, count, stored_window = self._windows.get(
                key, (now, 0, window_seconds)
            )
            if now - started_at >= stored_window:
                started_at, count, stored_window = now, 0, window_seconds
            limited = count >= quota
            if not limited:
                if key not in self._windows and len(self._windows) >= self._max_entries:
                    self._prune_expired(now)
                    if len(self._windows) >= self._max_entries:
                        # Python dict 保持插入顺序，清理过期键后仍满时淘汰最旧条目保证内存有界。
                        del self._windows[next(iter(self._windows))]
                self._windows[key] = (started_at, count + 1, window_seconds)
            retry_after = max(1, int(stored_window - (now - started_at)))
        return not limited, retry_after

    async def consume_once(
        self, namespace: str, token_key: str, ttl_seconds: int
    ) -> bool:
        """基于双时间窗口集合原子记录单次挑战凭证；窗口内重复提交返回 False 以阻止重放。"""
        now = monotonic()
        ttl = max(1, ttl_seconds)
        with self._lock:
            bucket = self._replay_buckets.get(namespace)
            if bucket is None:
                bucket = _DoubleWindowReplayBucket(
                    ttl, now, max_entries=self._max_entries
                )
                self._replay_buckets[namespace] = bucket
            return bucket.consume(token_key, ttl, now)

    async def get_counter(self, namespace: str, key: str) -> int:
        now = monotonic()
        full_key = (namespace, key)
        with self._lock:
            entry = self._counters.get(full_key)
            if entry is None:
                return 0
            expires_at, count = entry
            if expires_at <= now:
                self._counters.pop(full_key, None)
                return 0
            return count

    async def increment_counter(
        self, namespace: str, key: str, ttl_seconds: int
    ) -> int:
        now = monotonic()
        ttl = max(1, ttl_seconds)
        full_key = (namespace, key)
        with self._lock:
            if now - self._last_cleanup >= 60.0:
                self._prune_expired(now)
            entry = self._counters.get(full_key)
            count = 0 if entry is None or entry[0] <= now else entry[1]
            if (
                full_key not in self._counters
                and len(self._counters) >= self._max_entries
            ):
                self._prune_expired(now)
                if len(self._counters) >= self._max_entries:
                    del self._counters[next(iter(self._counters))]
            new_count = count + 1
            self._counters[full_key] = (now + ttl, new_count)
            return new_count

    async def reset_counter(self, namespace: str, key: str) -> None:
        with self._lock:
            self._counters.pop((namespace, key), None)

    async def is_ready(self) -> bool:
        return True


class RedisRateLimitStore:
    _CONSUME = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return {count, redis.call('TTL', KEYS[1])}
"""
    _INCREMENT_COUNTER = """
local count = redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], ARGV[1])
return count
"""

    def __init__(self, url: str, key_prefix: str) -> None:
        try:
            from redis.asyncio import Redis
        except ImportError as error:
            raise RateLimitConfigurationError(
                "Redis rate limiting requires the rate-limit-redis extra"
            ) from error
        self._client = Redis.from_url(url)
        self._key_prefix = key_prefix

    async def start(self) -> None:
        try:
            await self._client.ping()
        except Exception as error:
            raise RateLimitConfigurationError(
                "Redis rate limiting is configured but Redis is unavailable"
            ) from error

    async def is_ready(self) -> bool:
        try:
            async with asyncio.timeout(2.0):
                await self._client.ping()
        except Exception:  # noqa: BLE001 - readiness probe must not leak backend errors
            return False
        return True

    async def close(self) -> None:
        await self._client.aclose()

    async def consume(
        self, subject: str, policy: str, revision: str, quota: int, window_seconds: int
    ) -> tuple[bool, int]:
        key = f"{self._key_prefix}:{revision}:{policy}:{subject}"
        try:
            count, ttl = await self._client.eval(
                self._CONSUME, 1, key, str(window_seconds)
            )
        except Exception as error:
            raise RateLimitBackendUnavailableError(
                "Redis rate limiter became unavailable"
            ) from error
        return int(count) <= quota, max(1, int(ttl))

    async def consume_once(
        self, namespace: str, token_key: str, ttl_seconds: int
    ) -> bool:
        """基于 Redis SET NX EX 实现多进程共享的单次挑战防重放。"""
        key = f"{self._key_prefix}:once:{namespace}:{token_key}"
        try:
            created = await self._client.set(key, "1", ex=max(1, ttl_seconds), nx=True)
        except Exception as error:
            raise RateLimitBackendUnavailableError(
                "Redis rate limiter became unavailable"
            ) from error
        return bool(created)

    async def get_counter(self, namespace: str, key: str) -> int:
        redis_key = f"{self._key_prefix}:counter:{namespace}:{key}"
        try:
            raw = await self._client.get(redis_key)
        except Exception as error:
            raise RateLimitBackendUnavailableError(
                "Redis rate limiter became unavailable"
            ) from error
        return int(raw) if raw is not None else 0

    async def increment_counter(
        self, namespace: str, key: str, ttl_seconds: int
    ) -> int:
        redis_key = f"{self._key_prefix}:counter:{namespace}:{key}"
        try:
            count = await self._client.eval(
                self._INCREMENT_COUNTER, 1, redis_key, str(max(1, ttl_seconds))
            )
        except Exception as error:
            raise RateLimitBackendUnavailableError(
                "Redis rate limiter became unavailable"
            ) from error
        return int(count)

    async def reset_counter(self, namespace: str, key: str) -> None:
        redis_key = f"{self._key_prefix}:counter:{namespace}:{key}"
        try:
            await self._client.delete(redis_key)
        except Exception as error:
            raise RateLimitBackendUnavailableError(
                "Redis rate limiter became unavailable"
            ) from error


class RateLimiter:
    def __init__(self, store: RateLimitStore, policies: RuntimePolicies) -> None:
        self._store = store
        self.update(policies)

    async def start(self) -> None:
        await self._store.start()

    async def is_ready(self) -> bool:
        return await self._store.is_ready()

    async def close(self) -> None:
        await self._store.close()

    def update(self, policies: RuntimePolicies) -> None:
        self._policies = {
            "normal": RateLimitPolicy(
                "normal",
                policies.normal_rate_limit_attempts,
                policies.normal_rate_limit_window_seconds,
            ),
            "expensive": RateLimitPolicy(
                "expensive",
                policies.expensive_rate_limit_attempts,
                policies.expensive_rate_limit_window_seconds,
            ),
        }
        serialized = ";".join(
            f"{policy.name}:{policy.quota}:{policy.window_seconds}"
            for policy in self._policies.values()
        )
        self._revision = sha256(serialized.encode("ascii")).hexdigest()[:16]

    async def consume(self, subject: str, policy_name: str) -> tuple[bool, int]:
        policy = self._policies[policy_name]
        return await self._store.consume(
            subject,
            policy.name,
            self._revision,
            policy.quota,
            policy.window_seconds,
        )

    async def consume_once(
        self, namespace: str, token_key: str, ttl_seconds: int
    ) -> bool:
        return await self._store.consume_once(namespace, token_key, ttl_seconds)

    async def get_counter(self, namespace: str, key: str) -> int:
        return await self._store.get_counter(namespace, key)

    async def increment_counter(
        self, namespace: str, key: str, ttl_seconds: int
    ) -> int:
        return await self._store.increment_counter(namespace, key, ttl_seconds)

    async def reset_counter(self, namespace: str, key: str) -> None:
        await self._store.reset_counter(namespace, key)


def extract_real_ip(request: Request) -> str | None:
    """仅从反向代理写入的 X-Real-IP 提取并规范化客户端 IP。

    故意忽略 X-Forwarded-For 与 request.client.host，避免复杂 CDN/LB 拓扑下误伤边缘节点 IP，
    或因未配置可信代理链导致伪造头绕过限流。
    """
    raw = request.headers.get("x-real-ip")
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate:
        return None
    try:
        return ip_address(candidate).compressed
    except ValueError:
        return None


async def enforce_subject_rate_limit(
    request: Request, subject: str, policy: str
) -> None:
    """按指定主体与策略执行限流，超限时统一返回 429 rate_limited。"""
    allowed, retry_after = await request.app.state.resources.rate_limiter.consume(
        subject, policy
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail={"code": "rate_limited", "message": "Too many requests"},
            headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
        )


async def enforce_anonymous_ip_rate_limit(
    request: Request, scope: str, policy: str
) -> None:
    """在管理员显式开启后，仅依据 X-Real-IP 对匿名入口限流。

    故意忽略 X-Forwarded-For；当缺失或非法 X-Real-IP 时放行并输出节流告警，
    防止反向代理未正确配置请求头转发时将全部匿名流量误聚合到同一桶引发全站 429。
    """
    resources = request.app.state.resources
    await resources.ensure_fresh_policies()
    if not resources.policies.anonymous_ip_rate_limit_enabled:
        return
    real_ip = extract_real_ip(request)
    if real_ip is None:
        global _last_missing_ip_warning_at
        now = monotonic()
        should_warn = False
        with _missing_ip_warning_lock:
            if (
                now - _last_missing_ip_warning_at
                >= _MISSING_IP_WARNING_INTERVAL_SECONDS
            ):
                _last_missing_ip_warning_at = now
                should_warn = True
        if should_warn:
            logger.warning(
                "Anonymous IP rate limiting is enabled, but request is missing a valid "
                "X-Real-IP header; bypassing IP limit for scope=%s. Check reverse proxy header forwarding.",
                scope,
            )
        return
    bucket = sha256(real_ip.encode("utf-8")).hexdigest()[:32]
    await enforce_subject_rate_limit(request, f"{scope}:{bucket}", policy)


def create_rate_limiter(
    settings: Settings, policies: RuntimePolicies | None = None
) -> RateLimiter:
    if settings.rate_limit_backend == "redis":
        if not settings.rate_limit_redis_url:
            raise RateLimitConfigurationError(
                "DOMAINSMANAGER_RATE_LIMIT_REDIS_URL is required for Redis rate limiting"
            )
        store: RateLimitStore = RedisRateLimitStore(
            settings.rate_limit_redis_url, settings.rate_limit_redis_key_prefix
        )
    else:
        store = MemoryRateLimitStore()
    return RateLimiter(store, policies or RuntimePolicies())
