from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.builtin.gg import (
    ChannelIslesWhoisParser,
)
from domainsmanager_lookup._internal.whois_profiles.key_value import WhoisFieldMap
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_je_profile() -> WhoisProfile:
    # .je 与 .gg 同由 Island Networks / CIDR 运营，复用 ChannelIslesWhoisParser
    return WhoisProfile(
        key="je",
        suffixes=("je",),
        query_strategy=StandardWhoisQuery(),
        parser=ChannelIslesWhoisParser(
            key="je",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain",),
                registrar=("Registrar",),
                registrar_url=("Registrar URL",),
                status=("Domain Status",),
                registered_at=("Registered on",),
                nameserver=("Name Server",),
            ),
            not_found_markers=("NOT FOUND",),
        ),
    )
