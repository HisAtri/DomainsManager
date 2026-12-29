from pydantic import Field

from domainsmanager_api.schemas.domains import StrictModel


class RefreshPolicyResponse(StrictModel):
    successful_refresh_ttl_seconds: int = Field(ge=0)


class RefreshPolicyPatch(StrictModel):
    # 与全局配置注册表 successful_refresh_ttl_seconds 上限（30 天）保持一致，
    # 避免落库超大整数后在 reload_global_policies 构造 timedelta 时触发 OverflowError。
    successful_refresh_ttl_seconds: int = Field(ge=0, le=2_592_000)
