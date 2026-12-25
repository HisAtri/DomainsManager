from datetime import UTC, datetime

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


class IlWhoisParser(KeyValueWhoisParser):
    """ISOC-IL 使用日-月-年日期格式（如 11-01-1996）。"""

    def parse_date(self, value: str | None) -> datetime | None:
        if value is not None:
            try:
                return datetime.strptime(value.strip(), "%d-%m-%Y").replace(tzinfo=UTC)
            except ValueError:
                pass
        return super().parse_date(value)


def create_il_profile() -> WhoisProfile:
    return WhoisProfile(
        key="il",
        suffixes=("il",),
        query_strategy=StandardWhoisQuery(),
        parser=IlWhoisParser(
            key="il",
            version="1",
            fields=WhoisFieldMap(
                domain=("domain",),
                registrar=("registrar name",),
                status=("status",),
                registered_at=("assigned",),
                expires_at=("validity",),
                nameserver=("nserver",),
                dnssec=("DNSSEC",),
            ),
            not_found_markers=("% No data was found to match the request criteria.",),
        ),
    )
