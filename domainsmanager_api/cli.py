import os

import uvicorn

from domainsmanager_api.settings import get_settings


def _configured_workers() -> int:
    raw = os.environ.get("DOMAINSMANAGER_WORKERS") or os.environ.get("WEB_CONCURRENCY")
    if not raw:
        return 1
    try:
        return max(1, int(raw))
    except ValueError:
        return 1


def main() -> None:
    settings = get_settings()
    workers = _configured_workers()
    # 多进程启动时若未显式配置密钥，每个进程会各自生成随机密钥导致跨进程认证失效。
    if workers > 1 and (
        settings.jwt_secret_key is None
        or not settings.jwt_secret_key.get_secret_value()
        or settings.refresh_token_pepper is None
        or not settings.refresh_token_pepper.get_secret_value()
    ):
        raise SystemExit(
            "DOMAINSMANAGER_JWT_SECRET_KEY and DOMAINSMANAGER_REFRESH_TOKEN_PEPPER "
            "must be configured when running multiple API workers."
        )
    # 内存限流与防重放集合（PoW/CAPTCHA）仅存在于单进程内存中，多 Worker 下会造成配额放大与跨进程重放。
    if workers > 1 and settings.rate_limit_backend == "memory":
        raise SystemExit(
            "DOMAINSMANAGER_RATE_LIMIT_BACKEND=redis must be configured "
            "when running multiple API workers."
        )
    uvicorn.run(
        "domainsmanager_api.main:app",
        host=settings.server_host,
        port=settings.server_port,
        workers=workers,
    )
