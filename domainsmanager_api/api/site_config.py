from __future__ import annotations

import hashlib
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from domainsmanager_api.dependencies import RuntimeSettingsDependency, get_session
from domainsmanager_api.global_setting_registry import (
    GLOBAL_SETTING_BY_KEY,
    SITE_SETTINGS,
)
from domainsmanager_api.schemas.site_config import PublicSiteConfig
from domainsmanager_persistence.models import GlobalSetting

router = APIRouter(prefix="/site", tags=["Site configuration"])
_EXTRA_PUBLIC_KEYS = (
    "registration_enabled",
    "smtp_enabled",
    "email_verification_enabled",
    "anti_bot_mode",
    "pow_mode",
    "turnstile_site_key",
)


@router.get(
    "/config", response_model=PublicSiteConfig, operation_id="getPublicSiteConfig"
)
async def get_public_site_config(
    request: Request,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: RuntimeSettingsDependency,
) -> PublicSiteConfig | Response:
    all_keys = [item.key for item in SITE_SETTINGS] + list(_EXTRA_PUBLIC_KEYS)
    rows = {
        row.key: row
        for row in (
            await session.execute(
                select(GlobalSetting).where(GlobalSetting.key.in_(all_keys))
            )
        ).scalars()
    }
    values: dict[str, object] = {}
    revisions: list[str] = []
    for definition in SITE_SETTINGS:
        row = rows.get(definition.key)
        if row is None:
            values[definition.key] = definition.default(settings)
        elif definition.kind == "json":
            values[definition.key] = json.loads(row.value)
            revisions.append(f"{row.key}:{row.version}")
        else:
            values[definition.key] = row.value
            revisions.append(f"{row.key}:{row.version}")

    # 将反机器人与邮箱验证开关一并纳入 ETag 计算，避免配置变更后客户端仍命中 304。
    for key in _EXTRA_PUBLIC_KEYS:
        row = rows.get(key)
        if row is not None:
            revisions.append(f"{row.key}:{row.version}")

    def read_bool(key: str) -> bool:
        row = rows.get(key)
        return (
            row.value == "true"
            if row is not None
            else bool(GLOBAL_SETTING_BY_KEY[key].default(settings))
        )

    def read_str(key: str) -> str:
        row = rows.get(key)
        return (
            row.value
            if row is not None
            else str(GLOBAL_SETTING_BY_KEY[key].default(settings))
        )

    revision = hashlib.sha256("|".join(revisions).encode()).hexdigest()[:16]
    etag = f'"{revision}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    return PublicSiteConfig(
        revision=revision,
        registration_enabled=read_bool("registration_enabled"),
        smtp_enabled=read_bool("smtp_enabled"),
        email_verification_enabled=read_bool("email_verification_enabled"),
        anti_bot_mode=read_str("anti_bot_mode"),
        pow_mode=read_str("pow_mode"),
        turnstile_site_key=read_str("turnstile_site_key"),
        **values,
    )
