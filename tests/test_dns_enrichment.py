from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdataclass
import dns.rdatatype
import dns.rrset
import httpx
import pytest

from domainsmanager_lookup import DnsUpstream, parse_dns_upstreams
from domainsmanager_lookup._internal.clients.dns import DnspythonClient
from domainsmanager_lookup._internal.models.domain import NormalizedDomain
from domainsmanager_lookup._internal.models.registry import RegistryEndpoint
from domainsmanager_lookup._internal.models.response import RawLookupResponse
from domainsmanager_lookup._internal.normalization.domain import DomainNormalizer
from domainsmanager_lookup._internal.services.domain_lookup import DomainLookupService

NOW = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)


def _make_response(
    query: dns.message.Message,
    *,
    rcode: dns.rcode.Rcode = dns.rcode.NOERROR,
    aa: bool = False,
    answer: list[dns.rrset.RRset] | None = None,
    authority: list[dns.rrset.RRset] | None = None,
) -> dns.message.Message:
    response = dns.message.make_response(query)
    response.set_rcode(rcode)
    if aa:
        response.flags |= dns.flags.AA
    else:
        response.flags &= ~dns.flags.AA
    for rrset in answer or ():
        response.answer.append(rrset)
    for rrset in authority or ():
        response.authority.append(rrset)
    return response


class FakeDnsTransportClient(DnspythonClient):
    """离线测试用 DNS 客户端：记录传输调用并按钩子返回真实 dnspython 报文。"""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.calls: list[tuple] = []
        self.udp_handler = None
        self.tcp_handler = None
        self.tls_handler = None
        self.doh_handler = None
        self.system_ns: tuple[DnsUpstream, ...] = ()
        self.bootstrap_ips: dict[str, str] = {}

    def _system_nameservers(self) -> tuple[DnsUpstream, ...]:
        return self.system_ns

    async def _bootstrap_resolve(self, hostname: str) -> str | None:
        self.calls.append(("bootstrap", hostname))
        return self.bootstrap_ips.get(hostname)

    async def _send_udp(self, query, where, port, *, timeout):
        self.calls.append(
            ("udp", where, port, query.question[0].name.to_text(), query.flags)
        )
        if self.udp_handler is None:
            raise TimeoutError("udp unavailable")
        return self.udp_handler(query, where, port)

    async def _send_tcp(self, query, where, port, *, timeout):
        self.calls.append(
            ("tcp", where, port, query.question[0].name.to_text(), query.flags)
        )
        if self.tcp_handler is None:
            raise TimeoutError("tcp unavailable")
        return self.tcp_handler(query, where, port)

    async def _send_tls(self, query, where, port, *, server_hostname, timeout):
        self.calls.append(
            ("tls", where, port, server_hostname, query.question[0].name.to_text())
        )
        if self.tls_handler is None:
            raise TimeoutError("tls unavailable")
        return self.tls_handler(query, where, port, server_hostname)

    async def _send_doh(self, query, url, *, timeout):
        self.calls.append(("doh", url, query.question[0].name.to_text()))
        if self.doh_handler is None:
            raise TimeoutError("doh unavailable")
        return self.doh_handler(query, url)


@pytest.mark.unit
def test_parse_dns_upstreams_valid_and_normalization() -> None:
    assert parse_dns_upstreams(None) == ()
    assert parse_dns_upstreams("") == ()
    assert parse_dns_upstreams("   \n\t\n ") == ()

    raw = """
    https://dns.google
    HTTPS://1.1.1.1/dns-query
    https://dns.google/dns-query
    tls://1.1.1.1
    tls://dns.google:853
    tcp://8.8.8.8
    udp://9.9.9.9
    udp://[2606:4700:4700::1111]:5353
    https://[2606:4700:4700::1111]:8443/custom
    """
    parsed = parse_dns_upstreams(raw)
    assert parsed == (
        DnsUpstream(
            scheme="https",
            host="dns.google",
            port=443,
            url="https://dns.google/dns-query",
            is_ip=False,
        ),
        DnsUpstream(
            scheme="https",
            host="1.1.1.1",
            port=443,
            url="https://1.1.1.1/dns-query",
            is_ip=True,
        ),
        DnsUpstream(scheme="tls", host="1.1.1.1", port=853, is_ip=True),
        DnsUpstream(scheme="tls", host="dns.google", port=853, is_ip=False),
        DnsUpstream(scheme="tcp", host="8.8.8.8", port=53, is_ip=True),
        DnsUpstream(scheme="udp", host="9.9.9.9", port=53, is_ip=True),
        DnsUpstream(
            scheme="udp",
            host="2606:4700:4700::1111",
            port=5353,
            is_ip=True,
        ),
        DnsUpstream(
            scheme="https",
            host="2606:4700:4700::1111",
            port=8443,
            url="https://[2606:4700:4700::1111]:8443/custom",
            is_ip=True,
        ),
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "raw",
    [
        "1.1.1.1",
        "1.1.1.1:53",
        "http://1.1.1.1/dns-query",
        "doq://1.1.1.1",
        "udp://dns.google",
        "tcp://dns.google:53",
        "udp://1.1.1.1/dns-query",
        "tcp://1.1.1.1?foo=bar",
        "tls://1.1.1.1/dns-query",
        "tls://dns.google?a=1",
        "udp://1.1.1.1:0",
        "udp://1.1.1.1:70000",
        "https://1.1.1.1/dns-query#frag",
        "https://user:pass@1.1.1.1/dns-query",
        "tls://user@dns.google",
        "udp://1.1.1.1\n" * 11,
    ],
)
def test_parse_dns_upstreams_rejects_invalid_entries(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_dns_upstreams(raw)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_ds_query_statuses_and_cd_flag() -> None:
    normalizer = DomainNormalizer()
    domain = normalizer.normalize("example.de")

    client = FakeDnsTransportClient(upstreams=parse_dns_upstreams("udp://1.1.1.1"))

    # 1. NOERROR + DS -> True，且确认发送了 RD=1 与 CD=1。
    def with_ds(query, where, port):
        assert query.flags & dns.flags.RD
        assert query.flags & dns.flags.CD
        rr = dns.rrset.from_text(
            "example.de.",
            300,
            "IN",
            "DS",
            "12345 13 2 0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF",
        )
        return _make_response(query, answer=[rr])

    client.udp_handler = with_ds
    assert await client.query_dnssec_delegation(domain) is True

    # 命中缓存，不重复发送查询。
    assert len(client.calls) == 1
    assert await client.query_dnssec_delegation(domain) is True
    assert len(client.calls) == 1

    # 2. force_refresh=True 跳过缓存；NOERROR 无 DS -> False。
    client.udp_handler = lambda q, w, p: _make_response(q)
    assert await client.query_dnssec_delegation(domain, force_refresh=True) is False
    assert len(client.calls) == 2

    # 3. NXDOMAIN -> None（不得误报 False），且不覆盖缓存。
    client.udp_handler = lambda q, w, p: _make_response(q, rcode=dns.rcode.NXDOMAIN)
    assert await client.query_dnssec_delegation(domain, force_refresh=True) is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_failover_udp_truncation_dot_sni_and_doh_wire() -> None:
    normalizer = DomainNormalizer()
    domain = normalizer.normalize("example.com")

    # 多上游 Failover：https 失败 -> tls（域名引导解析+SNI）返回 SERVFAIL -> tcp 失败 -> udp 截断转 tcp 成功。
    client = FakeDnsTransportClient(
        upstreams=parse_dns_upstreams(
            "https://1.1.1.1/dns-query\ntls://dns.google\ntcp://8.8.8.8\nudp://9.9.9.9"
        )
    )
    client.bootstrap_ips["dns.google"] = "8.8.4.4"
    client.tls_handler = lambda q, w, p, sni: _make_response(
        q, rcode=dns.rcode.SERVFAIL
    )

    def udp_truncated(query, where, port):
        if where == "9.9.9.9":
            raise dns.message.Truncated()
        raise TimeoutError()

    def tcp_answer(query, where, port):
        if where == "8.8.8.8":
            raise TimeoutError("tcp primary down")
        assert where == "9.9.9.9"
        return _make_response(query)

    client.udp_handler = udp_truncated
    client.tcp_handler = tcp_answer

    assert await client.query_dnssec_delegation(domain) is False
    assert ("doh", "https://1.1.1.1/dns-query", "example.com.") in client.calls
    assert ("bootstrap", "dns.google") in client.calls
    assert ("tls", "8.8.4.4", 853, "dns.google", "example.com.") in client.calls
    assert any(c[0] == "tcp" and c[1] == "9.9.9.9" for c in client.calls)

    # 验证真实 _send_doh 使用 RFC 8484 POST application/dns-message 并正确解码二进制响应。
    seen_request: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_request.append(request)
        q = dns.message.from_wire(request.content)
        rr = dns.rrset.from_text(
            "example.com.",
            300,
            "IN",
            "DS",
            "2371 13 2 0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF0123456789ABCDEF",
        )
        wire = _make_response(q, answer=[rr]).to_wire()
        return httpx.Response(
            200,
            content=wire,
            headers={"Content-Type": "application/dns-message"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        doh_client = DnspythonClient(
            http_client=http,
            upstreams=parse_dns_upstreams("https://1.1.1.1/dns-query"),
        )
        assert await doh_client.query_dnssec_delegation(domain) is True

    assert len(seen_request) == 1
    assert seen_request[0].method == "POST"
    assert seen_request[0].headers["content-type"] == "application/dns-message"
    assert seen_request[0].headers["accept"] == "application/dns-message"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_delegation_ns_parent_fallback_and_referral_rules() -> None:
    normalizer = DomainNormalizer()
    domain = normalizer.normalize("example.co.uk")

    client = FakeDnsTransportClient(upstreams=parse_dns_upstreams("udp://1.1.1.1"))

    def udp_handler(query, where, port):
        qname = query.question[0].name.to_text()
        qtype = query.question[0].rdtype
        if where == "1.1.1.1":
            # co.uk 无独立 NS（NODATA），应回退查询 uk。
            if qname == "co.uk." and qtype == dns.rdatatype.NS:
                return _make_response(query)
            if qname == "uk." and qtype == dns.rdatatype.NS:
                return _make_response(
                    query,
                    answer=[
                        dns.rrset.from_text("uk.", 3600, "IN", "NS", "nsa.nic.uk.")
                    ],
                )
            if qname == "nsa.nic.uk." and qtype == dns.rdatatype.A:
                return _make_response(
                    query,
                    answer=[
                        dns.rrset.from_text(
                            "nsa.nic.uk.", 3600, "IN", "A", "156.154.100.3"
                        )
                    ],
                )
        if where == "156.154.100.3":
            # 确认向父区权威服务器发送的是 RD=0 非递归查询。
            assert not (query.flags & dns.flags.RD)
            return _make_response(
                query,
                aa=False,
                authority=[
                    dns.rrset.from_text(
                        "example.co.uk.", 600, "IN", "NS", "NS2.EXAMPLE.ORG."
                    ),
                    dns.rrset.from_text(
                        "example.co.uk.", 600, "IN", "NS", "ns1.example.org."
                    ),
                    # 上级后缀无关转介应被忽略。
                    dns.rrset.from_text("uk.", 600, "IN", "NS", "nsa.nic.uk."),
                ],
            )
        return _make_response(query, rcode=dns.rcode.NXDOMAIN)

    client.udp_handler = udp_handler
    result = await client.query_delegation_nameservers(domain)
    assert result == ["ns1.example.org", "ns2.example.org"]

    # 父子同区 AA=1 从 Answer 段提取；53 端口不可达时 fail-open 返回 []。
    de_domain = normalizer.normalize("nic.de")
    client2 = FakeDnsTransportClient(upstreams=parse_dns_upstreams("udp://1.1.1.1"))

    def de_udp_handler(query, where, port):
        qname = query.question[0].name.to_text()
        qtype = query.question[0].rdtype
        if where == "1.1.1.1":
            if qname == "de." and qtype == dns.rdatatype.NS:
                return _make_response(
                    query,
                    answer=[dns.rrset.from_text("de.", 3600, "IN", "NS", "a.nic.de.")],
                )
            if qname == "a.nic.de." and qtype == dns.rdatatype.A:
                return _make_response(
                    query,
                    answer=[
                        dns.rrset.from_text("a.nic.de.", 3600, "IN", "A", "194.0.0.53")
                    ],
                )
        if where == "194.0.0.53":
            return _make_response(
                query,
                aa=True,
                answer=[
                    dns.rrset.from_text("nic.de.", 600, "IN", "NS", "f.nic.de."),
                    dns.rrset.from_text("nic.de.", 600, "IN", "NS", "a.nic.de."),
                ],
            )
        raise TimeoutError()

    client2.udp_handler = de_udp_handler
    assert await client2.query_delegation_nameservers(de_domain) == [
        "a.nic.de",
        "f.nic.de",
    ]

    # 父区端口 53 超时 -> fail-open 返回空列表。
    client3 = FakeDnsTransportClient(upstreams=parse_dns_upstreams("udp://1.1.1.1"))

    def timeout_parent(query, where, port):
        if where == "1.1.1.1":
            if query.question[0].rdtype == dns.rdatatype.NS:
                return _make_response(
                    query,
                    answer=[dns.rrset.from_text("de.", 3600, "IN", "NS", "a.nic.de.")],
                )
            return _make_response(
                query,
                answer=[
                    dns.rrset.from_text("a.nic.de.", 3600, "IN", "A", "194.0.0.53")
                ],
            )
        raise TimeoutError("port 53 blocked")

    client3.udp_handler = timeout_parent
    assert await client3.query_delegation_nameservers(de_domain) == []


class _FakeEndpointProvider:
    async def discover(self, domain: NormalizedDomain) -> RegistryEndpoint:
        return RegistryEndpoint(
            key=domain.public_suffix,
            tld=domain.tld,
            whois_server="whois.nic.de",
            rdap_urls=["https://rdap.example/"],
            source="manual",
            fetched_at=NOW,
            expires_at=NOW + timedelta(days=1),
        )


class _FakeClient:
    def __init__(self, protocol: str, body: str, status_code: int = 200) -> None:
        self._protocol = protocol
        self._body = body
        self._status_code = status_code

    async def query(
        self, domain: NormalizedDomain, endpoint: RegistryEndpoint
    ) -> RawLookupResponse:
        return RawLookupResponse(
            domain=domain.registrable_domain,
            protocol=self._protocol,  # type: ignore[arg-type]
            endpoint="test://endpoint",
            body=self._body,
            status_code=self._status_code,
            fetched_at=NOW,
            expires_at=NOW + timedelta(hours=6),
        )


class _StubDnsClient:
    def __init__(
        self,
        *,
        dnssec: bool | None = None,
        nameservers: list[str] | None = None,
        dnssec_error: Exception | None = None,
        ns_error: Exception | None = None,
    ) -> None:
        self.dnssec = dnssec
        self.nameservers = list(nameservers or [])
        self.dnssec_error = dnssec_error
        self.ns_error = ns_error
        self.dnssec_calls = 0
        self.ns_calls = 0
        self.configured: tuple[DnsUpstream, ...] = ()

    def configure_upstreams(self, upstreams: tuple[DnsUpstream, ...]) -> None:
        self.configured = upstreams

    async def query_dnssec_delegation(self, domain, *, force_refresh: bool = False):
        self.dnssec_calls += 1
        if self.dnssec_error is not None:
            raise self.dnssec_error
        return self.dnssec

    async def query_delegation_nameservers(
        self, domain, *, force_refresh: bool = False
    ):
        self.ns_calls += 1
        if self.ns_error is not None:
            raise self.ns_error
        return list(self.nameservers)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_lookup_service_dns_enrichment_precedence_and_fail_open() -> None:
    # 1. WHOIS 缺 DNSSEC 且有 NS：补全 DNSSEC=True，不触发父区 NS 回退。
    stub = _StubDnsClient(dnssec=True, nameservers=["ns9.fallback.example"])
    service = DomainLookupService(
        endpoint_provider=_FakeEndpointProvider(),
        clients={
            "whois": _FakeClient(
                "whois",
                "Domain: example.de\nNserver: ns1.example.de\nStatus: connect\n",
            )
        },
        protocol_order=("whois",),
        clock=lambda: NOW,
        dns_client=stub,
    )
    result = await service.lookup("example.de")
    assert result.info.dnssec.enabled is True
    assert result.info.nameservers == ["ns1.example.de"]
    assert stub.dnssec_calls == 1
    assert stub.ns_calls == 0

    # 2. WHOIS 缺 DNSSEC 且缺 NS：同时补全 DNSSEC 与父区委派 NS。
    stub2 = _StubDnsClient(dnssec=False, nameservers=["a.nic.de", "b.nic.de"])
    service2 = DomainLookupService(
        endpoint_provider=_FakeEndpointProvider(),
        clients={
            "whois": _FakeClient("whois", "Domain: example.de\nStatus: connect\n")
        },
        protocol_order=("whois",),
        clock=lambda: NOW,
        dns_client=stub2,
    )
    result2 = await service2.lookup("example.de")
    assert result2.info.dnssec.enabled is False
    assert result2.info.nameservers == ["a.nic.de", "b.nic.de"]
    assert stub2.ns_calls == 1

    # 3. DNS DS 返回 None 或抛异常时保留 RDAP 原值，且不使主查询失败。
    rdap_body = json.dumps(
        {
            "objectClassName": "domain",
            "ldhName": "example.com",
            "nameservers": [{"ldhName": "ns1.example.com"}],
            "secureDNS": {"delegationSigned": True},
        }
    )
    stub3 = _StubDnsClient(dnssec_error=TimeoutError("dns timeout"))
    service3 = DomainLookupService(
        endpoint_provider=_FakeEndpointProvider(),
        clients={"rdap": _FakeClient("rdap", rdap_body)},
        protocol_order=("rdap",),
        clock=lambda: NOW,
        dns_client=stub3,
    )
    result3 = await service3.lookup("example.com")
    assert result3.info.dnssec.enabled is True
    assert result3.info.nameservers == ["ns1.example.com"]

    # 4. 已释放域名（RDAP 404）跳过全部 DNS 补全。
    released_body = json.dumps({"errorCode": 404, "title": "Not Found"})
    stub4 = _StubDnsClient(dnssec=True, nameservers=["ns1.example.com"])
    service4 = DomainLookupService(
        endpoint_provider=_FakeEndpointProvider(),
        clients={"rdap": _FakeClient("rdap", released_body, status_code=404)},
        protocol_order=("rdap",),
        clock=lambda: NOW,
        dns_client=stub4,
    )
    result4 = await service4.lookup("released.com")
    assert result4.info.expiration_status == "released"
    assert stub4.dnssec_calls == 0
    assert stub4.ns_calls == 0
