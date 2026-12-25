from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_sa_profile() -> WhoisProfile:
    # SaudiNIC（whois.nic.net.sa）返回精简字段，DNSSEC 取值为 signedDelegation / unsigned
    return WhoisProfile(
        key="sa",
        suffixes=("sa",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="sa",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain Name",),
                nameserver=("Name Server",),
                dnssec=("DNSSEC",),
            ),
            not_found_markers=("No Match for domain:",),
        ),
    )
