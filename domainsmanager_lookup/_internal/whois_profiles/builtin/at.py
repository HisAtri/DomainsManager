from datetime import UTC, datetime

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


class AtWhoisParser(KeyValueWhoisParser):
    """NIC.AT 使用紧凑时间戳（如 20030610 00:00:00）。"""

    def parse_date(self, value: str | None) -> datetime | None:
        if value is not None:
            try:
                return datetime.strptime(value.strip(), "%Y%m%d %H:%M:%S").replace(
                    tzinfo=UTC
                )
            except ValueError:
                pass
        return super().parse_date(value)


def create_at_profile() -> WhoisProfile:
    return WhoisProfile(
        key="at",
        suffixes=("at",),
        query_strategy=StandardWhoisQuery(),
        parser=AtWhoisParser(
            key="at",
            version="1",
            fields=WhoisFieldMap(
                domain=("domain",),
                registrar=("registrar",),
                registered_at=("registered",),
                updated_at=("changed",),
                nameserver=("nserver",),
                dnssec=("DNSSEC",),
            ),
            not_found_markers=("% nothing found",),
        ),
    )
