from datetime import UTC, datetime

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


class TrWhoisParser(KeyValueWhoisParser):
    """TRABIS（whois.trabis.gov.tr）使用 `** Section:` 分块与点填充日期键（Created on....:）。"""

    @staticmethod
    def _read_fields(body: str) -> dict[str, list[str]]:
        values = KeyValueWhoisParser._read_fields(body)
        section = ""
        for line in body.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("** Domain Name:"):
                values["domain name"] = [stripped.split(":", 1)[1].strip()]
                continue
            if stripped.startswith("** ") and stripped.endswith(":"):
                section = stripped[3:-1].strip()
                continue
            if section == "Registrar" and stripped.startswith("Organization Name"):
                if ":" in stripped:
                    values["registrar"] = [stripped.split(":", 1)[1].strip()]
            elif section == "Domain Servers":
                values.setdefault("name server", []).append(stripped)
            elif section == "Additional Info" and ":" in stripped:
                raw_key, raw_val = stripped.split(":", 1)
                clean_key = raw_key.rstrip(". ").strip().casefold()
                if clean_key in {"created on", "expires on"}:
                    values.setdefault(clean_key, []).append(raw_val.strip().rstrip("."))
        return values

    def parse_date(self, value: str | None) -> datetime | None:
        if value is not None:
            candidate = value.strip().rstrip(".")
            try:
                return datetime.strptime(candidate, "%Y-%b-%d").replace(tzinfo=UTC)
            except ValueError:
                pass
        return super().parse_date(value)


def create_tr_profile() -> WhoisProfile:
    return WhoisProfile(
        key="tr",
        suffixes=("tr",),
        query_strategy=StandardWhoisQuery(),
        parser=TrWhoisParser(
            key="tr",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain Name",),
                registrar=("Registrar",),
                status=("Domain Status",),
                registered_at=("Created on",),
                expires_at=("Expires on",),
                updated_at=("Last Update Time",),
                nameserver=("Name Server",),
            ),
            not_found_markers=("No match found for ",),
        ),
    )
