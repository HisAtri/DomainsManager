from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_mx_profile() -> WhoisProfile:
    # NIC Mexico（whois.mx）使用 URL 作为注册商网址、DNS 行携带主机名与胶水 IP
    return WhoisProfile(
        key="mx",
        suffixes=("mx",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="mx",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain Name",),
                registrar=("Registrar",),
                registrar_url=("URL",),
                registered_at=("Created On",),
                expires_at=("Expiration Date",),
                updated_at=("Last Updated On",),
                nameserver=("DNS",),
            ),
            not_found_markers=("No_Se_Encontro_El_Objeto/Object_Not_Found",),
        ),
    )
