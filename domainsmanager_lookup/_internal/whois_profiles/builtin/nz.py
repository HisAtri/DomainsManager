from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import KeyValueWhoisParser
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_nz_profile() -> WhoisProfile:
    # IRS（whois.irs.net.nz）返回标准 EPP Key-Value 格式
    return WhoisProfile(
        key="nz",
        suffixes=("nz",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="nz",
            version="1",
            not_found_markers=("Not found:",),
        ),
    )
