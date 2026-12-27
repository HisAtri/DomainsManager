"""独立运维控制 CLI（appctl）。

与 API/Worker 复用同一套 Settings 与数据库配置，避免依赖主进程 stdin，
在单进程、多 Worker（uvicorn --workers）、systemd 与容器环境下均可获得一致结果。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Sequence

from domainsmanager_api.anti_bot_escape import (
    build_escape_path,
    build_escape_url,
    create_one_time_escape,
)
from domainsmanager_api.resources import create_resources
from domainsmanager_api.settings import Settings, get_settings
from domainsmanager_persistence.models import GlobalSetting


async def _run_escape_login(
    settings: Settings,
    *,
    as_json: bool = False,
    output: Callable[[str], None] = print,
    error_output: Callable[[str], None] | None = None,
) -> int:
    err = error_output or (lambda msg: print(msg, file=sys.stderr))
    resources = create_resources(settings)
    try:
        if not await resources.database_ready():
            err(
                "Database is not ready or migrations are pending. "
                "Run domainsmanager-migrate first."
            )
            return 1
        async with resources.sessions() as session:
            token, row = await create_one_time_escape(session)
            site_url_row = await session.get(GlobalSetting, "site_url")
            site_url = site_url_row.value if site_url_row is not None else None
        path = build_escape_path(token)
        url = build_escape_url(token, site_url)
        expires_at = row.expires_at.isoformat() if row.expires_at is not None else None
        if as_json:
            output(
                json.dumps(
                    {
                        "event": "anti_bot_escape_created",
                        "kind": row.kind,
                        "path": path,
                        "url": url,
                        "expires_at": expires_at,
                    },
                    separators=(",", ":"),
                )
            )
        else:
            output(
                "已生成一次性应急逃生登录入口（15 分钟有效，不限登录用户，单次登录成功后失效）："
            )
            if url:
                output(f"URL:        {url}")
            output(f"Path:       {path}")
            if expires_at:
                output(f"Expires At: {expires_at}")
        return 0
    finally:
        await resources.close()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="appctl",
        description="DomainsManager operational control CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    escape_parser = subparsers.add_parser(
        "escape-login",
        help="Generate a 15-minute one-time anti-bot escape login link.",
    )
    escape_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )
    return parser


async def run(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    output: Callable[[str], None] = print,
    error_output: Callable[[str], None] | None = None,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    effective_settings = settings or get_settings()
    if args.command == "escape-login":
        return await _run_escape_login(
            effective_settings,
            as_json=bool(args.as_json),
            output=output,
            error_output=error_output,
        )
    parser.error(f"unknown command: {args.command}")
    return 2


def main(argv: Sequence[str] | None = None) -> None:
    raise SystemExit(asyncio.run(run(argv)))


if __name__ == "__main__":
    main()
