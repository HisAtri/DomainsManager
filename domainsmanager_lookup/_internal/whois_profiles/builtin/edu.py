from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


class EduWhoisParser(KeyValueWhoisParser):
    """EDUCAUSE 将名称服务器放在 Name Servers: 下的缩进块中。"""

    @staticmethod
    def _read_fields(body: str) -> dict[str, list[str]]:
        values = KeyValueWhoisParser._read_fields(body)
        in_nameservers = False
        for line in body.splitlines():
            stripped = line.strip()
            if stripped == "Name Servers:":
                in_nameservers = True
                continue
            if in_nameservers:
                if not stripped:
                    in_nameservers = False
                    continue
                values.setdefault("name server", []).append(stripped)
        return values


def create_edu_profile() -> WhoisProfile:
    return WhoisProfile(
        key="edu",
        suffixes=("edu",),
        query_strategy=StandardWhoisQuery(),
        parser=EduWhoisParser(
            key="edu",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain Name",),
                registered_at=("Domain record activated",),
                expires_at=("Domain expires",),
                updated_at=("Domain record last updated",),
                nameserver=("Name Server",),
            ),
            not_found_markers=(
                "The domain name you requested was not found in our database.",
                "NO MATCH:",
            ),
        ),
    )
