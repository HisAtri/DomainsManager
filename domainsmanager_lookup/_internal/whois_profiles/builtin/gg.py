import re
from datetime import UTC, datetime

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery

# 匹配 `Registered on 30th April 2003 at 00:00:00.000`
_REGISTERED_ON_RE = re.compile(
    r"^Registered on\s+(\d{1,2})(?:st|nd|rd|th)\s+([A-Za-z]+\s+\d{4}\s+at\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?)$"
)
# 匹配 `MarkMonitor Inc. (http://www.markmonitor.com)`
_REGISTRAR_URL_RE = re.compile(r"^(.*?)\s*\((https?://[^)]+)\)$")


class ChannelIslesWhoisParser(KeyValueWhoisParser):
    """Island Networks / CIDR 后端（.gg 与 .je 共用）采用纯缩进分块结构。"""

    @staticmethod
    def _read_fields(body: str) -> dict[str, list[str]]:
        values: dict[str, list[str]] = {}
        section = ""
        for line in body.splitlines():
            if not line.strip():
                section = ""
                continue
            if not line[0].isspace() and line.strip().endswith(":"):
                section = line.strip()[:-1]
                continue
            if not line[0].isspace():
                section = ""
                continue
            stripped = line.strip()
            if section == "Domain":
                values.setdefault("domain", []).append(stripped)
            elif section == "Domain Status":
                values.setdefault("domain status", []).append(stripped)
            elif section == "Registrar":
                match = _REGISTRAR_URL_RE.match(stripped)
                if match:
                    values["registrar"] = [match.group(1).strip()]
                    values["registrar url"] = [match.group(2).strip()]
                else:
                    values["registrar"] = [stripped]
            elif section == "Relevant dates" and stripped.startswith("Registered on "):
                values.setdefault("registered on", []).append(stripped)
            elif section == "Name servers":
                values.setdefault("name server", []).append(stripped)
        return values

    def parse_date(self, value: str | None) -> datetime | None:
        if value is not None:
            match = _REGISTERED_ON_RE.match(value.strip())
            if match:
                normalized = f"{match.group(1)} {match.group(2)}"
                for fmt in ("%d %B %Y at %H:%M:%S.%f", "%d %B %Y at %H:%M:%S"):
                    try:
                        return datetime.strptime(normalized, fmt).replace(tzinfo=UTC)
                    except ValueError:
                        continue
        return super().parse_date(value)


def create_gg_profile() -> WhoisProfile:
    return WhoisProfile(
        key="gg",
        suffixes=("gg",),
        query_strategy=StandardWhoisQuery(),
        parser=ChannelIslesWhoisParser(
            key="gg",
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
