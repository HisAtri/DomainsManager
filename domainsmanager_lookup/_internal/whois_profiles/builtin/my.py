from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import KeyValueWhoisParser
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_my_profile() -> WhoisProfile:
    # MYNIC（whois.mynic.my）返回标准 EPP Key-Value 格式
    return WhoisProfile(
        key="my",
        suffixes=("my",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="my",
            version="1",
            not_found_markers=(" is available for registration",),
        ),
    )
