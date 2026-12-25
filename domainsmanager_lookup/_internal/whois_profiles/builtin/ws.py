from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


def create_ws_profile() -> WhoisProfile:
    # .ws（whois.website.ws）仅返回 Registrar Registration Expiration Date，需纳入 expires_at 候选
    return WhoisProfile(
        key="ws",
        suffixes=("ws",),
        query_strategy=StandardWhoisQuery(),
        parser=KeyValueWhoisParser(
            key="ws",
            version="1",
            fields=WhoisFieldMap(
                handle=("Domain ID", "Registry Domain ID"),
                expires_at=(
                    "Registry Expiry Date",
                    "Registrar Registration Expiration Date",
                    "Expiration Date",
                ),
            ),
            not_found_markers=("The queried object does not exist:",),
        ),
    )
