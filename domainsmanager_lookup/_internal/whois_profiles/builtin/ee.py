import re

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


class EeWhoisParser(KeyValueWhoisParser):
    def _read_fields(self, body: str) -> dict[str, list[str]]:
        # name、changed 等字段在多个段落重复，按段读取才能避免误用联系人信息。
        # 仅空行后的独立标题是段头，空值字段不能截断当前段。
        sections = re.split(
            r"(?m)(?:\A|(?<=\n)[ \t]*\r?\n)([^\r\n:]+):[ \t]*\r?$", body
        )
        values: dict[str, list[str]] = {}
        for index in range(1, len(sections) - 1, 2):
            section = sections[index].strip().casefold()
            fields = super()._read_fields(sections[index + 1])
            if section == "domain":
                values.update(fields)
            elif section == "registrar":
                for source, target in (
                    ("name", "registrar name"),
                    ("url", "registrar url"),
                ):
                    if source in fields:
                        values[target] = fields[source]
            elif section == "name servers" and "nserver" in fields:
                values["nserver"] = fields["nserver"]
        return values


def create_ee_profile() -> WhoisProfile:
    return WhoisProfile(
        key="ee",
        suffixes=("ee",),
        query_strategy=StandardWhoisQuery(),
        parser=EeWhoisParser(
            key="ee",
            version="1",
            fields=WhoisFieldMap(
                domain=("name",),
                registrar=("registrar name",),
                registrar_url=("registrar url",),
                status=("status",),
                registered_at=("registered",),
                expires_at=("expire",),
                updated_at=("changed",),
                nameserver=("nserver",),
            ),
            not_found_markers=("Domain not found",),
        ),
    )
