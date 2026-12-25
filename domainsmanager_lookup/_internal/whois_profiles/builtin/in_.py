from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import KeyValueWhoisParser
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery

# NIXI 统一托管 .in 与以下 15 个印度多语种 IDN ccTLD（均由 whois.nixiregistry.in 提供标准 EPP 格式）
_IN_IDN_SUFFIXES = (
    "xn--2scrj9c",
    "xn--3hcrj9c",
    "xn--45br5cyl",
    "xn--45brj9c",
    "xn--fpcrj9c3d",
    "xn--gecrj9c",
    "xn--h2breg3eve",
    "xn--h2brj9c",
    "xn--h2brj9c8c",
    "xn--mgbbh1a",
    "xn--mgbbh1a71e",
    "xn--mgbgu82a",
    "xn--rvc1e0am3e",
    "xn--s9brj9c",
    "xn--xkc2dl3a5ee0h",
)


def create_in_profile() -> WhoisProfile:
    return WhoisProfile(
        key="in",
        suffixes=("in", *_IN_IDN_SUFFIXES),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="in",
            version="1",
            not_found_markers=(" is available for registration",),
        ),
    )
