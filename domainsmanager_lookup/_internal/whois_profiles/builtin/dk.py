from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_dk_profile() -> WhoisProfile:
    # Punktum dk（whois.punktum.dk）的 NS 字段键名为 Hostname，DNSSEC 为 Signed/Unsigned delegation
    return WhoisProfile(
        key="dk",
        suffixes=("dk",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="dk",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain",),
                status=("Status",),
                registered_at=("Registered",),
                expires_at=("Expires",),
                nameserver=("Hostname",),
                dnssec=("DNSSEC",),
            ),
            not_found_markers=("No entries found for the selected source.",),
        ),
    )
