from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_ie_profile() -> WhoisProfile:
    # weare.ie（.ie）固定返回 Registrar IANA ID: not applicable，省略该字段映射避免产生无意义告警
    return WhoisProfile(
        key="ie",
        suffixes=("ie",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="ie",
            version="1",
            fields=WhoisFieldMap(
                registrar_id=(),
            ),
            not_found_markers=("Not found:",),
        ),
    )
