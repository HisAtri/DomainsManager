from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_hu_profile() -> WhoisProfile:
    # NIC.HU 43 端口仅返回精简字段（domain 与 record created）
    return WhoisProfile(
        key="hu",
        suffixes=("hu",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="hu",
            version="1",
            fields=WhoisFieldMap(
                domain=("domain",),
                registered_at=("record created",),
            ),
            not_found_markers=("Nincs talalat / No match",),
        ),
    )
