import re
from datetime import UTC, datetime

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.models import WhoisResponseStatus
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery


class RegionalWhoisParser(KeyValueWhoisParser):
    def classify(self, body: str) -> WhoisResponseStatus:
        # 这些注册局在正常记录内也返回域名字段，必须先判断明确的空闲状态。
        if self.key == "lv" and re.search(r"(?im)^Status:\s*free\s*$", body):
            return WhoisResponseStatus.NOT_FOUND
        if self.key == "bg" and re.search(
            r"(?im)^registration status:\s*available\s*$", body
        ):
            return WhoisResponseStatus.NOT_FOUND
        return super().classify(body)

    def _read_fields(self, body: str) -> dict[str, list[str]]:
        values = super()._read_fields(body)
        if self.key == "bg":
            if values.get("domain name"):
                values["domain name"] = [values["domain name"][0].split()[0]]
            match = re.search(
                r"(?ims)^NAME SERVER INFORMATION:\s*\n(.*?)(?:\n\s*\n|\Z)", body
            )
            if match:
                values["name server"] = [
                    line.split()[0]
                    for line in match.group(1).splitlines()
                    if line.strip()
                ]
        if self.key in {"mo", "sm"}:
            # 名称服务器是无字段标签的独立段落，不能把其他段落当作服务器。
            heading = "Domain name servers:" if self.key == "mo" else "DNS Servers:"
            match = re.search(rf"(?im)^{re.escape(heading)}\s*\n((?:[^\n]+\n?)*)", body)
            if match:
                values["name server"] = [
                    line.strip()
                    for line in match.group(1).splitlines()
                    if re.fullmatch(r"[\w.-]+\.[\w.-]+", line.strip())
                ]
        if self.key == "mo":
            for label, pattern in (
                ("created", r"(?im)^Record created on\s+(.+)$"),
                ("expires", r"(?im)^Record expires on\s+(.+)$"),
            ):
                match = re.search(pattern, body)
                if match:
                    values[label] = [match.group(1).strip()]
        if self.key == "lv" and values.get("nserver") == ["-"]:
            del values["nserver"]
        return values

    def parse_date(self, value: str | None) -> datetime | None:
        if value and self.key in {"mk", "sm"}:
            for fmt in (
                ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y") if self.key == "mk" else ("%d/%m/%Y",)
            ):
                try:
                    return datetime.strptime(value.strip(), fmt).replace(tzinfo=UTC)
                except ValueError:
                    continue
        return super().parse_date(value)


def create_regional_profiles() -> tuple[WhoisProfile, ...]:
    # 字段及未注册提示均来自各注册局 43 端口的实测响应。
    configs = (
        (
            "lv",
            ("lv",),
            WhoisFieldMap(
                domain=("Domain",),
                status=("Status",),
                nameserver=("Nserver",),
                updated_at=(),
            ),
            (),
        ),
        (
            "bg",
            ("bg",),
            WhoisFieldMap(
                domain=("DOMAIN NAME",),
                status=("registration status",),
                nameserver=("Name Server",),
            ),
            (),
        ),
        (
            "mo",
            ("mo", "xn--mix891f"),
            WhoisFieldMap(
                # 注册局对 IDN 同时返回 Unicode 与 Punycode，内部统一使用 ASCII。
                domain=("Domain Name(Punycode)", "Domain Name"),
                registered_at=("created",),
                expires_at=("expires",),
                nameserver=("Name Server",),
            ),
            ("No match for",),
        ),
        (
            "md",
            ("md",),
            WhoisFieldMap(
                domain=("Domain name",),
                status=("Domain state",),
                registered_at=("Registered on",),
                expires_at=("Expires on",),
                nameserver=("NameServer",),
            ),
            ("No entries found [ No match for ]",),
        ),
        (
            "ci",
            ("ci",),
            WhoisFieldMap(),
            ("The queried object does not exist: No Object Found",),
        ),
        (
            "mk",
            ("mk",),
            WhoisFieldMap(
                domain=("domain",),
                registrar=("registrar",),
                registered_at=("registered",),
                expires_at=("expire",),
                updated_at=("changed",),
                nameserver=("nserver",),
            ),
            ("%ERROR:101: no entries found",),
        ),
        (
            "mc",
            ("mc",),
            WhoisFieldMap(
                domain=("Domain",),
                registrar=("Registrar",),
                status=("Status",),
                registered_at=("Created",),
                expires_at=("Expires on",),
                updated_at=("Last update",),
                nameserver=("nserver",),
            ),
            ("No data found for domain",),
        ),
        (
            "bo",
            ("bo",),
            WhoisFieldMap(
                domain=("Dominio",),
                registered_at=("Fecha de registro",),
                expires_at=("Fecha de vencimiento",),
            ),
            (),
        ),
        (
            "sm",
            ("sm",),
            WhoisFieldMap(
                domain=("Domain Name",),
                status=("Status",),
                registered_at=("Registration date",),
                nameserver=("Name Server",),
            ),
            ("No entries found.",),
        ),
        (
            "tc",
            ("tc",),
            WhoisFieldMap(
                registrar=("Sponsoring Registrar",),
                registrar_url=("Sponsoring Registrar URL",),
            ),
            ("Domain Status: No Object Found",),
        ),
    )
    return tuple(
        WhoisProfile(
            key=key,
            suffixes=suffixes,
            query_strategy=StandardWhoisQuery(),
            parser=RegionalWhoisParser(
                key=key, version="1", fields=fields, not_found_markers=markers
            ),
        )
        for key, suffixes, fields, markers in configs
    )
