from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


class SkWhoisParser(KeyValueWhoisParser):
    """SK-NIC 将多个状态放在逗号分隔的单行，且注册商名称位于 Registrar 段落的 Organization 字段。"""

    @staticmethod
    def _read_fields(body: str) -> dict[str, list[str]]:
        values = KeyValueWhoisParser._read_fields(body)
        statuses = values.get("domain status")
        if statuses:
            values["domain status"] = [
                item.strip()
                for raw in statuses
                for item in raw.split(",")
                if item.strip()
            ]
        in_registrar = False
        for line in body.splitlines():
            stripped = line.strip()
            if not stripped:
                in_registrar = False
                continue
            if stripped.startswith("Registrar:"):
                in_registrar = True
                continue
            if in_registrar and stripped.startswith(("Organization:", "Name:")):
                value = stripped.split(":", 1)[1].strip()
                if value:
                    values.setdefault("registrar name", []).append(value)
        return values


def create_sk_profile() -> WhoisProfile:
    return WhoisProfile(
        key="sk",
        suffixes=("sk",),
        query_strategy=StandardWhoisQuery(),
        parser=SkWhoisParser(
            key="sk",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain",),
                registrar=("Registrar Name", "Registrar"),
                status=("Domain Status",),
                registered_at=("Created",),
                expires_at=("Valid Until",),
                updated_at=("Updated",),
                nameserver=("Nameserver",),
            ),
            not_found_markers=("Domain not found.",),
        ),
    )
