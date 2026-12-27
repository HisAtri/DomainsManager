import json
import logging
import re
from time import perf_counter
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,128}$")
logger = logging.getLogger("domainsmanager.access")


class OAuthAccessLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn 的访问日志包含完整查询串；授权码与 state 不应进入日志。
        if isinstance(record.args, tuple) and len(record.args) == 5:
            path = record.args[2]
            if isinstance(path, str) and "/auth/oauth2/" in path:
                record.args = (
                    *record.args[:2],
                    path.split("?", 1)[0],
                    *record.args[3:],
                )
        return True


class RequestIdMiddleware:
    def __init__(self, app: ASGIApp, header_name: str = "X-Request-ID") -> None:
        self.app = app
        self.header_name = header_name
        self.header_bytes = header_name.lower().encode("ascii")
        access_logger = logging.getLogger("uvicorn.access")
        if not any(
            isinstance(item, OAuthAccessLogFilter) for item in access_logger.filters
        ):
            access_logger.addFilter(OAuthAccessLogFilter())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers", []))
        supplied = headers.get(self.header_bytes, b"").decode("ascii", errors="ignore")
        request_id = supplied if REQUEST_ID_PATTERN.fullmatch(supplied) else uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        started_at = perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                response_headers = list(message.get("headers", []))
                response_headers.append((self.header_bytes, request_id.encode("ascii")))
                existing_names = {name.lower() for name, _ in response_headers}
                # 统一注入基础浏览器安全响应头，避免点击劫持、MIME 嗅探与 Referer 泄露。
                for header_key, header_val in (
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                ):
                    if header_key not in existing_names:
                        response_headers.append((header_key, header_val))
                message["headers"] = response_headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            logger.info(
                json.dumps(
                    {
                        "event": "http_request",
                        "request_id": request_id,
                        "method": scope["method"],
                        "path": scope["path"],
                        "status_code": status_code,
                        "duration_ms": round((perf_counter() - started_at) * 1000, 3),
                    },
                    separators=(",", ":"),
                )
            )
