from datetime import UTC, datetime

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


class BeWhoisParser(KeyValueWhoisParser):
    """DNS Belgium 使用缩进分块承载 Registrar、Nameservers 与 Flags。"""

    @staticmethod
    def _read_fields(body: str) -> dict[str, list[str]]:
        values = KeyValueWhoisParser._read_fields(body)
        section = ""
        for line in body.splitlines():
            if not line.strip():
                section = ""
                continue
            # 顶层区块头不缩进且以冒号结尾（如 Registrar:、Nameservers:、Flags:）
            if not line[0].isspace() and line.strip().endswith(":"):
                section = line.strip()[:-1]
                continue
            if not line[0].isspace():
                section = ""
                continue
            stripped = line.strip()
            if section == "Registrar":
                if stripped.startswith("Name:"):
                    values["registrar"] = [stripped.split(":", 1)[1].strip()]
                elif stripped.startswith("Website:"):
                    values["registrar url"] = [stripped.split(":", 1)[1].strip()]
            elif section == "Nameservers":
                values.setdefault("name server", []).append(stripped)
            elif section == "Flags":
                values.setdefault("domain status", []).append(stripped)
        return values

    def parse_date(self, value: str | None) -> datetime | None:
        if value is not None:
            try:
                return datetime.strptime(value.strip(), "%a %b %d %Y").replace(
                    tzinfo=UTC
                )
            except ValueError:
                pass
        return super().parse_date(value)


def create_be_profile() -> WhoisProfile:
    return WhoisProfile(
        key="be",
        suffixes=("be",),
        query_strategy=StandardWhoisQuery(),
        parser=BeWhoisParser(
            key="be",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain",),
                registrar=("Registrar",),
                registrar_url=("Registrar URL",),
                status=("Domain Status", "Status"),
                registered_at=("Registered",),
                nameserver=("Name Server",),
            ),
            not_found_markers=("Status:\tAVAILABLE", "Status: AVAILABLE"),
        ),
    )
