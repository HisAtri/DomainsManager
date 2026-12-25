from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_ae_profile() -> WhoisProfile:
    # .ae（AEDA）响应使用 Registrar Name / Status / Name Server，不包含日期字段
    return WhoisProfile(
        key="ae",
        suffixes=("ae",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="ae",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain Name",),
                registrar=("Registrar Name",),
                status=("Status",),
                nameserver=("Name Server",),
            ),
            not_found_markers=("No Data Found",),
        ),
    )
