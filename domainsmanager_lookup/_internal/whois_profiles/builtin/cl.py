from datetime import UTC, datetime, timedelta, timezone

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery

# 智利本地时区缩写：CLST（夏令时 UTC-3）与 CLT（标准时 UTC-4）
_CL_TIMEZONES = {
    "CLST": timezone(timedelta(hours=-3)),
    "CLT": timezone(timedelta(hours=-4)),
}


class ClWhoisParser(KeyValueWhoisParser):
    def parse_date(self, value: str | None) -> datetime | None:
        if value is not None:
            parts = value.strip().rsplit(" ", 1)
            if len(parts) == 2 and parts[1] in _CL_TIMEZONES:
                try:
                    return (
                        datetime.strptime(parts[0], "%Y-%m-%d %H:%M:%S")
                        .replace(tzinfo=_CL_TIMEZONES[parts[1]])
                        .astimezone(UTC)
                    )
                except ValueError:
                    pass
        return super().parse_date(value)


def create_cl_profile() -> WhoisProfile:
    # NIC Chile 响应中不包含 Domain Name 行，由基类回退至请求域名
    return WhoisProfile(
        key="cl",
        suffixes=("cl",),
        query_strategy=StandardWhoisQuery(),
        parser=ClWhoisParser(
            key="cl",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain name",),
                registrar=("Registrar name",),
                registrar_url=("Registrar URL",),
                registered_at=("Creation date",),
                expires_at=("Expiration date",),
                nameserver=("Name server",),
            ),
            not_found_markers=(": no entries found.",),
        ),
    )
