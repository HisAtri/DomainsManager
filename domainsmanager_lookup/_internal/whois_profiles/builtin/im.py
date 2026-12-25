from datetime import UTC, datetime

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


class ImWhoisParser(KeyValueWhoisParser):
    """NIC.IM 的过期时间采用 DD/MM/YYYY HH:MM:SS 格式。"""

    def parse_date(self, value: str | None) -> datetime | None:
        if value is not None:
            try:
                return datetime.strptime(value.strip(), "%d/%m/%Y %H:%M:%S").replace(
                    tzinfo=UTC
                )
            except ValueError:
                pass
        return super().parse_date(value)


def create_im_profile() -> WhoisProfile:
    return WhoisProfile(
        key="im",
        suffixes=("im",),
        query_strategy=StandardWhoisQuery(),
        parser=ImWhoisParser(
            key="im",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain Name",),
                expires_at=("Expiry Date",),
                nameserver=("Name Server",),
            ),
            not_found_markers=("was not found.",),
        ),
    )
