from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_nu_profile() -> WhoisProfile:
    # Internetstiftelsen（whois.iis.nu）与 .se 采用相同的小写 Key-Value 格式
    return WhoisProfile(
        key="nu",
        suffixes=("nu",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="nu",
            version="1",
            fields=WhoisFieldMap(
                domain=("domain",),
                registrar=("registrar",),
                status=("status", "state"),
                registered_at=("created",),
                expires_at=("expires",),
                updated_at=("modified",),
                nameserver=("nserver",),
                dnssec=("dnssec",),
            ),
            not_found_markers=("not found.",),
        ),
    )
