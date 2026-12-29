import re
from datetime import UTC, datetime, timedelta, timezone

from domainsmanager_lookup._internal.whois_profiles.base import WhoisProfile
from domainsmanager_lookup._internal.whois_profiles.key_value import (
    KeyValueWhoisParser,
    WhoisFieldMap,
)
from domainsmanager_lookup._internal.whois_profiles.query import StandardWhoisQuery

_JST = timezone(timedelta(hours=9))
# 匹配通用 .jp 的 `[Field] value` 以及属性型 .co.jp 的 `a. [Field] value`
_JP_FIELD_RE = re.compile(r"^(?:[a-z]\.\s+)?\[([^\]]+)\]\s*(.*)$")
# 属性型 .co.jp 的到期日嵌在 `[State] Connected (2027/03/31)` 的括号中
_JP_STATE_EXPIRY_RE = re.compile(r"^([A-Za-z]+)\s*\((\d{4}/\d{2}/\d{2})\)$")


class JpWhoisParser(KeyValueWhoisParser):
    """JPRS 英文响应（`/e`）使用方括号字段名，且通用型与属性型（如 .co.jp）字段略有差异。"""

    @staticmethod
    def _read_fields(body: str) -> dict[str, list[str]]:
        values: dict[str, list[str]] = {}
        for line in body.splitlines():
            match = _JP_FIELD_RE.match(line.strip())
            if not match:
                continue
            key = match.group(1).strip().casefold()
            val = match.group(2).strip()
            if key == "signing key":
                # Signing Key 非空代表已配置 DNSSEC，为空代表未签名
                values["dnssec"] = ["signed" if val else "unsigned"]
                continue
            if key == "state":
                state_match = _JP_STATE_EXPIRY_RE.match(val)
                if state_match:
                    values.setdefault("status", []).append(state_match.group(1))
                    values.setdefault("expires on", []).append(state_match.group(2))
                    continue
            if val:
                values.setdefault(key, []).append(val)
        return values

    def parse_date(self, value: str | None) -> datetime | None:
        if value is not None:
            candidate = value.strip()
            if candidate.endswith("(JST)"):
                ts = candidate[: -len("(JST)")].strip()
                try:
                    return (
                        datetime.strptime(ts, "%Y/%m/%d %H:%M:%S")
                        .replace(tzinfo=_JST)
                        .astimezone(UTC)
                    )
                except ValueError:
                    pass
            try:
                return (
                    datetime.strptime(candidate, "%Y/%m/%d")
                    .replace(tzinfo=_JST)
                    .astimezone(UTC)
                )
            except ValueError:
                pass
        return super().parse_date(value)


def create_jp_profile() -> WhoisProfile:
    # 追加 `/e` 让 JPRS 返回英文响应，避免日文字段名
    return WhoisProfile(
        key="jp",
        suffixes=("jp",),
        query_strategy=StandardWhoisQuery(template="{domain}/e\r\n"),
        parser=JpWhoisParser(
            key="jp",
            version="1",
            fields=WhoisFieldMap(
                domain=("Domain Name",),
                status=("Status", "State"),
                registered_at=("Created on", "Registered Date"),
                expires_at=("Expires on",),
                updated_at=("Last Updated", "Last Update"),
                nameserver=("Name Server",),
                dnssec=("DNSSEC",),
            ),
            not_found_markers=("No match!!",),
        ),
    )
