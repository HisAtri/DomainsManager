from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import KeyValueWhoisParser
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_me_profile() -> WhoisProfile:
    # .me 由 Identity Digital 提供标准 EPP Key-Value 响应
    return WhoisProfile(
        key="me",
        suffixes=("me",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="me",
            version="1",
            not_found_markers=("Domain not found.",),
        ),
    )
