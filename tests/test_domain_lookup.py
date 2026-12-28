import asyncio
import gzip
import json
import unittest
import zlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

from domainsmanager_lookup._internal.cache.memory import (
    MemoryDomainResponseCache,
    MemoryRegistryEndpointCache,
)
from domainsmanager_lookup._internal.clients.iana import IanaClient
from domainsmanager_lookup._internal.clients.iana_whois import IanaWhoisRecord
from domainsmanager_lookup._internal.clients.rdap import RdapClient
from domainsmanager_lookup._internal.clients.whois import WhoisClient
from domainsmanager_lookup._internal.errors import (
    LookupFailedError,
    UpstreamRateLimitError,
)
from domainsmanager_lookup._internal.models.registry import RegistryEndpoint
from domainsmanager_lookup._internal.models.response import RawLookupResponse
from domainsmanager_lookup._internal.normalization.domain import DomainNormalizer
from domainsmanager_lookup._internal.parsers.rdap import RdapParser
from domainsmanager_lookup._internal.parsers.whois import (
    ProfiledWhoisParser,
    WhoisParser,
)
from domainsmanager_lookup._internal.services.domain_lookup import DomainLookupService
from domainsmanager_lookup.endpoint_gate import EndpointRequestGate
from domainsmanager_lookup.facade import DomainLookup
from domainsmanager_lookup.memory_store import MemoryLookupStore
from domainsmanager_lookup.types import LookupErrorCode

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class FakeEndpointProvider:
    def __init__(
        self,
        rdap_url: str | None = "https://rdap.example",
        whois_server: str | None = "whois.example",
    ) -> None:
        self.calls = 0
        self.rdap_url = rdap_url
        self.whois_server = whois_server

    async def discover(self, domain):
        self.calls += 1
        await asyncio.sleep(0.01)
        return RegistryEndpoint(
            key=domain.public_suffix,
            tld=domain.tld,
            whois_server=self.whois_server,
            rdap_urls=[] if self.rdap_url is None else [self.rdap_url],
            fetched_at=NOW,
            expires_at=NOW + timedelta(days=1),
        )


class FakeClient:
    def __init__(
        self,
        protocol: str,
        body: str | Callable[[object], str],
        error: Exception | None = None,
    ):
        self.protocol = protocol
        self.body = body
        self.error = error
        self.calls = 0

    async def query(self, domain, endpoint):
        self.calls += 1
        if self.error is not None:
            raise self.error
        body = self.body(domain) if callable(self.body) else self.body
        return RawLookupResponse(
            domain=domain.registrable_domain,
            protocol=self.protocol,
            endpoint=f"{self.protocol}.example",
            body=body,
            fetched_at=NOW,
            expires_at=NOW + timedelta(hours=1),
        )


RDAP_BODY = """{
  "ldhName": "example.com",
  "handle": "EXAMPLE-1",
  "status": ["active"],
  "events": [
    {"eventAction": "registration", "eventDate": "2020-01-01T00:00:00Z"},
    {"eventAction": "expiration", "eventDate": "2030-01-01T00:00:00Z"}
  ],
  "nameservers": [{"ldhName": "NS1.EXAMPLE.COM"}],
  "secureDNS": {"delegationSigned": true}
}"""

WHOIS_BODY = """Domain Name: EXAMPLE.COM
Registry Domain ID: EXAMPLE-1
Registrar: Example Registrar
Registrar IANA ID: 123
Creation Date: 2020-01-01T00:00:00Z
Registry Expiry Date: 2030-01-01T00:00:00Z
Domain Status: active
Name Server: NS1.EXAMPLE.COM
DNSSEC: signed
"""


class DomainNormalizerTests(unittest.TestCase):
    def test_normalizes_idn_before_extracting_suffix(self):
        result = DomainNormalizer().normalize("WWW.食狮.公司.CN.")
        self.assertEqual(result.ascii_name, "www.xn--85x722f.xn--55qx5d.cn")
        self.assertEqual(result.registrable_domain, "xn--85x722f.xn--55qx5d.cn")
        self.assertEqual(result.tld, "cn")


class LegacyWhoisParserTests(unittest.TestCase):
    def test_normalizes_and_deduplicates_epp_statuses(self):
        parser = WhoisParser()
        domain = DomainNormalizer().normalize("example.com")
        response = RawLookupResponse(
            domain="example.com",
            protocol="whois",
            endpoint="whois.example",
            body="""Domain Name: EXAMPLE.COM
Domain Status: clientTransferProhibited https://icann.org/epp#clientTransferProhibited
Domain Status: CLIENTTRANSFERPROHIBITED
Domain Status: ok
""",
            fetched_at=NOW,
            expires_at=NOW,
        )

        result = parser.parse(response, domain)

        self.assertEqual(
            result.statuses,
            ["client transfer prohibited", "active"],
        )


class IanaClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_iana_whois_referral_and_suffix_as_cache_key(self):
        requested_paths: list[str] = []

        class FakeIanaWhoisClient:
            async def lookup_domain(self, name: str) -> IanaWhoisRecord:
                self.name = name
                return IanaWhoisRecord(
                    domain="uk",
                    referral_server="whois.nic.uk",
                    whois_server="whois.nic.uk",
                )

        whois_client = FakeIanaWhoisClient()

        def handler(request: httpx.Request) -> httpx.Response:
            requested_paths.append(request.url.path)
            return httpx.Response(
                200,
                json={
                    "services": [
                        [["uk"], ["https://rdap.nominet.uk/uk"]],
                    ]
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as http_client:
            endpoint = await IanaClient(
                http_client=http_client, whois_client=whois_client
            ).discover(DomainNormalizer().normalize("example.co.uk"))

        self.assertEqual(whois_client.name, "example.co.uk")
        self.assertNotIn("/domains/root/db/uk.html", requested_paths)
        self.assertEqual(endpoint.key, "co.uk")
        self.assertEqual(endpoint.whois_server, "whois.nic.uk")
        self.assertEqual(endpoint.rdap_urls, ["https://rdap.nominet.uk/uk"])


class DomainLookupServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_rate_limit_retry_time_survives_lookup_fallback_processing(self):
        retry_after = datetime.now(UTC) + timedelta(minutes=3)
        service = DomainLookupService(
            endpoint_provider=FakeEndpointProvider(whois_server=None),
            clients={
                "rdap": FakeClient(
                    "rdap",
                    RDAP_BODY,
                    error=UpstreamRateLimitError(
                        "rdap", "https://rdap.example", retry_after=retry_after
                    ),
                )
            },
            parsers={"rdap": RdapParser()},
            protocol_order=("rdap",),
            endpoint_gate=EndpointRequestGate(MemoryLookupStore()),
        )

        with self.assertRaises(LookupFailedError) as raised:
            await service.lookup("example.com", force_refresh=True)
        self.assertEqual(raised.exception.retry_after, retry_after)

    async def test_uses_registry_related_rdap_for_registrar_expiration(self):
        requests: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(str(request.url))
            if request.url.host == "registry.example":
                return httpx.Response(
                    200,
                    json={
                        "objectClassName": "domain",
                        "ldhName": "example.com",
                        "events": [
                            {
                                "eventAction": "expiration",
                                "eventDate": "2027-08-04T00:00:00Z",
                            }
                        ],
                        "links": [
                            {
                                "rel": "related",
                                "type": "application/rdap+json",
                                "href": "https://registrar.example/domain/example.com",
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "objectClassName": "domain",
                    "ldhName": "example.com",
                    "events": [
                        {
                            "eventAction": "registrar expiration",
                            "eventDate": "2026-08-04T00:00:00Z",
                        }
                    ],
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as http_client:
            service = DomainLookupService(
                response_cache=MemoryDomainResponseCache(),
                endpoint_provider=FakeEndpointProvider("https://registry.example"),
                clients={"rdap": RdapClient(http_client=http_client)},
                parsers={"rdap": RdapParser()},
                protocol_order=("rdap",),
                clock=lambda: NOW,
            )
            first = await service.lookup("example.com")
            second = await service.lookup("example.com")

        self.assertEqual(first.info.dates.registry_expires_at.year, 2027)
        self.assertEqual(first.info.dates.registrar_expires_at.year, 2026)
        self.assertIsNotNone(first.registrar_response)
        self.assertTrue(second.response_cache_hit)
        self.assertEqual(
            requests,
            [
                "https://registry.example/domain/example.com",
                "https://registrar.example/domain/example.com",
            ],
        )

    async def test_registrar_rdap_expiration_fills_registrar_expires_at(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "registry.example":
                return httpx.Response(
                    200,
                    json={
                        "objectClassName": "domain",
                        "ldhName": "example.com",
                        "events": [
                            {
                                "eventAction": "expiration",
                                "eventDate": "2027-08-04T00:00:00Z",
                            }
                        ],
                        "links": [
                            {
                                "rel": "related",
                                "type": "application/rdap+json",
                                "href": "https://registrar.example/domain/example.com",
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "objectClassName": "domain",
                    "ldhName": "example.com",
                    "events": [
                        {
                            "eventAction": "expiration",
                            "eventDate": "2026-08-04T00:00:00Z",
                        }
                    ],
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as http_client:
            service = DomainLookupService(
                response_cache=MemoryDomainResponseCache(),
                endpoint_provider=FakeEndpointProvider("https://registry.example"),
                clients={"rdap": RdapClient(http_client=http_client)},
                parsers={"rdap": RdapParser()},
                protocol_order=("rdap",),
                clock=lambda: NOW,
            )
            result = await service.lookup("example.com")

        self.assertEqual(result.info.dates.registry_expires_at.year, 2027)
        self.assertEqual(result.info.dates.registrar_expires_at.year, 2026)

    async def test_falls_back_to_registry_expiration_when_registrar_rdap_has_no_dates(
        self,
    ):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "registry.example":
                return httpx.Response(
                    200,
                    json={
                        "objectClassName": "domain",
                        "ldhName": "example.com",
                        "events": [
                            {
                                "eventAction": "expiration",
                                "eventDate": "2027-08-04T00:00:00Z",
                            }
                        ],
                        "links": [
                            {
                                "rel": "related",
                                "type": "application/rdap+json",
                                "href": "https://registrar.example/domain/example.com",
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "objectClassName": "domain",
                    "ldhName": "example.com",
                    "events": [],
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as http_client:
            service = DomainLookupService(
                response_cache=MemoryDomainResponseCache(),
                endpoint_provider=FakeEndpointProvider("https://registry.example"),
                clients={"rdap": RdapClient(http_client=http_client)},
                parsers={"rdap": RdapParser()},
                protocol_order=("rdap",),
                clock=lambda: NOW,
            )
            result = await service.lookup("example.com")

        self.assertEqual(result.info.dates.registry_expires_at.year, 2027)
        self.assertEqual(result.info.dates.registrar_expires_at.year, 2027)

    async def test_reuses_raw_response_cache(self):
        provider = FakeEndpointProvider()
        rdap = FakeClient("rdap", RDAP_BODY)
        service = DomainLookupService(
            response_cache=MemoryDomainResponseCache(),
            endpoint_cache=MemoryRegistryEndpointCache(),
            endpoint_provider=provider,
            clients={"rdap": rdap},
            parsers={"rdap": RdapParser()},
            protocol_order=("rdap",),
            clock=lambda: NOW,
        )

        first = await service.lookup("www.example.com")
        second = await service.lookup("example.com")

        self.assertFalse(first.response_cache_hit)
        self.assertTrue(second.response_cache_hit)
        self.assertEqual(rdap.calls, 1)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(second.info.dates.expires_at.year, 2030)

    async def test_falls_back_from_rdap_to_whois(self):
        provider = FakeEndpointProvider()
        rdap = FakeClient("rdap", "", error=OSError("RDAP unavailable"))
        whois = FakeClient("whois", WHOIS_BODY)
        service = DomainLookupService(
            endpoint_provider=provider,
            clients={"rdap": rdap, "whois": whois},
            parsers={"rdap": RdapParser(), "whois": WhoisParser()},
            clock=lambda: NOW,
        )

        result = await service.lookup("example.com")

        self.assertEqual(result.info.source, "whois")
        self.assertEqual(result.info.dates.registry_expires_at.year, 2030)
        self.assertEqual(result.info.dates.registrar_expires_at.year, 2030)
        self.assertEqual(result.info.expiration_status, "active")
        self.assertEqual(rdap.calls, 1)
        self.assertEqual(whois.calls, 1)
        self.assertEqual(provider.calls, 1)

    async def test_uses_whois_directly_when_rdap_endpoint_is_missing(self):
        provider = FakeEndpointProvider(rdap_url=None)
        rdap = FakeClient("rdap", RDAP_BODY)
        whois = FakeClient("whois", WHOIS_BODY)
        service = DomainLookupService(
            endpoint_provider=provider,
            clients={"rdap": rdap, "whois": whois},
            parsers={"rdap": RdapParser(), "whois": WhoisParser()},
            clock=lambda: NOW,
        )

        result = await service.lookup("example.com")

        self.assertEqual(result.info.source, "whois")
        self.assertEqual(rdap.calls, 0)
        self.assertEqual(whois.calls, 1)

    async def test_fails_when_rdap_fallback_has_no_whois_profile(self):
        rdap = FakeClient("rdap", "", error=OSError("RDAP unavailable"))
        service = DomainLookupService(
            endpoint_provider=FakeEndpointProvider(),
            clients={"rdap": rdap, "whois": WhoisClient()},
            parsers={"rdap": RdapParser(), "whois": ProfiledWhoisParser()},
            clock=lambda: NOW,
        )

        with self.assertRaisesRegex(LookupFailedError, "Profile"):
            await service.lookup("example.com")

        self.assertEqual(rdap.calls, 1)

    async def test_fails_without_querying_when_no_protocol_endpoint_exists(self):
        rdap = FakeClient("rdap", RDAP_BODY)
        whois = FakeClient("whois", WHOIS_BODY)
        service = DomainLookupService(
            endpoint_provider=FakeEndpointProvider(
                rdap_url=None,
                whois_server=None,
            ),
            clients={"rdap": rdap, "whois": whois},
            parsers={"rdap": RdapParser(), "whois": WhoisParser()},
            clock=lambda: NOW,
        )

        with self.assertRaises(LookupFailedError):
            await service.lookup("example.com")

        self.assertEqual(rdap.calls, 0)
        self.assertEqual(whois.calls, 0)

    async def test_fails_when_rdap_and_whois_are_unavailable(self):
        rdap = FakeClient("rdap", "", error=OSError("RDAP unavailable"))
        whois = FakeClient("whois", "", error=OSError("WHOIS unavailable"))
        service = DomainLookupService(
            endpoint_provider=FakeEndpointProvider(),
            clients={"rdap": rdap, "whois": whois},
            parsers={"rdap": RdapParser(), "whois": WhoisParser()},
            clock=lambda: NOW,
        )

        with self.assertRaises(LookupFailedError):
            await service.lookup("example.com")

        self.assertEqual(rdap.calls, 1)
        self.assertEqual(whois.calls, 1)

    async def test_registry_rdap_not_found_marks_domain_released_without_whois(self):
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                404,
                json={
                    "errorCode": 404,
                    "title": "Not Found",
                    "description": ["The requested domain does not exist."],
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as http_client:
            whois = FakeClient("whois", WHOIS_BODY)
            service = DomainLookupService(
                endpoint_provider=FakeEndpointProvider("https://registry.example"),
                clients={
                    "rdap": RdapClient(http_client=http_client),
                    "whois": whois,
                },
                parsers={"rdap": RdapParser(), "whois": WhoisParser()},
                clock=lambda: NOW,
            )
            result = await service.lookup("example.com")

        self.assertEqual(result.info.expiration_status, "released")
        self.assertEqual(result.info.expiration_checked_at, NOW)
        self.assertEqual(result.response.status_code, 404)
        self.assertEqual(whois.calls, 0)

    async def test_falls_back_when_rdap_json_has_wrong_root_type(self):
        provider = FakeEndpointProvider()
        rdap = FakeClient("rdap", "[]")
        whois = FakeClient("whois", WHOIS_BODY)
        service = DomainLookupService(
            endpoint_provider=provider,
            clients={"rdap": rdap, "whois": whois},
            parsers={"rdap": RdapParser(), "whois": WhoisParser()},
            clock=lambda: NOW,
        )

        result = await service.lookup("example.com")

        self.assertEqual(result.info.source, "whois")
        self.assertEqual(rdap.calls, 1)
        self.assertEqual(whois.calls, 1)

    async def test_checks_all_protocol_caches_before_network(self):
        cache = MemoryDomainResponseCache()
        await cache.save(
            RawLookupResponse(
                domain="example.com",
                protocol="whois",
                endpoint="whois.cached.example",
                body=WHOIS_BODY,
                fetched_at=NOW,
                expires_at=NOW + timedelta(hours=1),
            )
        )
        provider = FakeEndpointProvider()
        rdap = FakeClient("rdap", RDAP_BODY)
        whois = FakeClient("whois", WHOIS_BODY)
        service = DomainLookupService(
            response_cache=cache,
            endpoint_provider=provider,
            clients={"rdap": rdap, "whois": whois},
            parsers={"rdap": RdapParser(), "whois": WhoisParser()},
            clock=lambda: NOW,
        )

        result = await service.lookup("example.com")

        self.assertTrue(result.response_cache_hit)
        self.assertEqual(result.info.source, "whois")
        self.assertEqual(provider.calls, 0)
        self.assertEqual(rdap.calls, 0)
        self.assertEqual(whois.calls, 0)

    async def test_batch_lookup_coalesces_endpoint_discovery(self):
        provider = FakeEndpointProvider()
        rdap = FakeClient(
            "rdap",
            lambda domain: RDAP_BODY.replace("example.com", domain.registrable_domain),
        )
        service = DomainLookupService(
            endpoint_provider=provider,
            clients={"rdap": rdap},
            parsers={"rdap": RdapParser()},
            protocol_order=("rdap",),
            clock=lambda: NOW,
        )

        results = await service.lookup_many(
            ["example.com", "another-example.com"],
            concurrency=2,
        )

        self.assertEqual(len(results), 2)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(rdap.calls, 2)

    async def test_rdap_and_iana_clients_reject_oversized_responses(self):
        from domainsmanager_lookup._internal.errors import (
            EndpointDiscoveryError,
            ProtocolUnavailableError,
        )

        domain = DomainNormalizer().normalize("example.com")
        endpoint = RegistryEndpoint(
            key="com",
            tld="com",
            rdap_urls=["https://rdap.example"],
            fetched_at=NOW,
            expires_at=NOW + timedelta(days=1),
        )

        class OversizedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(4):
                    yield b"x" * 1024

        def stream_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=OversizedStream())

        def header_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Length": "4096"},
                content=b"small",
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(stream_handler)
        ) as http_client:
            with self.assertRaises(ProtocolUnavailableError):
                await RdapClient(
                    http_client=http_client, max_response_bytes=1024
                ).query(domain, endpoint)
            with self.assertRaises(EndpointDiscoveryError):
                await IanaClient(
                    http_client=http_client,
                    max_response_bytes=1024,
                )._discover_rdap("example.com")

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(header_handler)
        ) as http_client:
            with self.assertRaises(ProtocolUnavailableError):
                await RdapClient(
                    http_client=http_client, max_response_bytes=1024
                ).query(domain, endpoint)
            with self.assertRaises(EndpointDiscoveryError):
                await IanaClient(
                    http_client=http_client,
                    max_response_bytes=1024,
                )._discover_rdap("example.com")

    async def test_iana_client_decodes_gzip_and_deflate_bootstrap_responses(self):
        class FakeIanaWhoisClient:
            async def lookup_domain(self, _name: str) -> IanaWhoisRecord:
                return IanaWhoisRecord(
                    domain="cx",
                    referral_server="whois.nic.cx",
                    whois_server="whois.nic.cx",
                )

        raw = json.dumps(
            {
                "services": [
                    [["cx"], ["https://rdap.nic.cx/"]],
                    [["com"], ["https://rdap.verisign.com/com/v1/"]],
                ]
            }
        ).encode("utf-8")

        for encoding, payload in (
            ("gzip", gzip.compress(raw)),
            ("deflate", zlib.compress(raw)),
        ):

            def handler(
                _request: httpx.Request,
                _encoding: str = encoding,
                _payload: bytes = payload,
            ) -> httpx.Response:
                return httpx.Response(
                    200,
                    headers={
                        "Content-Type": "application/json; charset=utf-8",
                        "Content-Encoding": _encoding,
                        "Content-Length": str(len(_payload)),
                    },
                    content=_payload,
                )

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as http_client:
                endpoint = await IanaClient(
                    http_client=http_client,
                    whois_client=FakeIanaWhoisClient(),
                ).discover(DomainNormalizer().normalize("example.cx"))

            self.assertEqual(endpoint.rdap_urls, ["https://rdap.nic.cx/"])
            self.assertEqual(endpoint.whois_server, "whois.nic.cx")
            self.assertTrue(endpoint.is_fresh(endpoint.fetched_at))

    async def test_rdap_client_decodes_gzip_and_caps_decompressed_size(self):
        from domainsmanager_lookup._internal.errors import ProtocolUnavailableError

        domain = DomainNormalizer().normalize("example.cx")
        endpoint = RegistryEndpoint(
            key="cx",
            tld="cx",
            rdap_urls=["https://rdap.nic.cx/"],
            fetched_at=NOW,
            expires_at=NOW + timedelta(days=1),
        )
        compressed = gzip.compress(
            RDAP_BODY.replace("example.com", "example.cx").encode("utf-8")
        )

        def ok_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={
                    "Content-Type": "application/rdap+json; charset=utf-8",
                    "Content-Encoding": "gzip",
                    "Content-Length": str(len(compressed)),
                },
                content=compressed,
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(ok_handler)
        ) as http_client:
            response = await RdapClient(http_client=http_client).query(domain, endpoint)
        info = RdapParser().parse(response, domain)
        self.assertEqual(info.domain, "example.cx")

        # 压缩后体积很小但解压后超限时仍应拒绝，防止 gzip 炸弹导致 OOM。
        bomb = gzip.compress(b"x" * 4096)
        self.assertLess(len(bomb), 1024)

        def bomb_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={
                    "Content-Type": "application/rdap+json",
                    "Content-Encoding": "gzip",
                    "Content-Length": str(len(bomb)),
                },
                content=bomb,
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(bomb_handler)
        ) as http_client:
            with self.assertRaises(ProtocolUnavailableError):
                await RdapClient(
                    http_client=http_client, max_response_bytes=1024
                ).query(domain, endpoint)

    async def test_partial_iana_discovery_failure_is_not_cached(self):
        class FakeIanaWhoisClient:
            async def lookup_domain(self, _name: str) -> IanaWhoisRecord:
                return IanaWhoisRecord(
                    domain="cx",
                    referral_server="whois.nic.cx",
                    whois_server="whois.nic.cx",
                )

        bootstrap_calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal bootstrap_calls
            if request.url.host == "data.iana.org":
                bootstrap_calls += 1
                if bootstrap_calls == 1:
                    return httpx.Response(503, content=b"unavailable")
                return httpx.Response(
                    200,
                    json={"services": [[["cx"], ["https://rdap.nic.cx/"]]]},
                )
            return httpx.Response(
                200,
                headers={"Content-Type": "application/rdap+json"},
                content=RDAP_BODY.replace("example.com", "example.cx").encode("utf-8"),
            )

        endpoint_cache = MemoryRegistryEndpointCache()
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as http_client:
            provider = IanaClient(
                http_client=http_client,
                whois_client=FakeIanaWhoisClient(),
            )
            partial = await provider.discover(
                DomainNormalizer().normalize("example.cx")
            )
            self.assertFalse(partial.is_fresh(partial.fetched_at))
            self.assertEqual(partial.rdap_urls, [])
            self.assertEqual(partial.whois_server, "whois.nic.cx")

            # 重置计数后走 DomainLookupService，确认残缺结果不会写入端点缓存。
            bootstrap_calls = 0
            service = DomainLookupService(
                endpoint_cache=endpoint_cache,
                endpoint_provider=provider,
                clients={
                    "rdap": RdapClient(http_client=http_client),
                    "whois": WhoisClient(),
                },
                parsers={"rdap": RdapParser(), "whois": ProfiledWhoisParser()},
                clock=lambda: NOW,
            )
            with self.assertRaises(LookupFailedError):
                await service.lookup("example.cx")
            self.assertIsNone(await endpoint_cache.get_fresh("cx", NOW))

            # 上游 RDAP bootstrap 恢复后重新发现并成功走 RDAP。
            result = await service.lookup("example.cx")
            self.assertEqual(result.info.source, "rdap")
            self.assertEqual(result.info.domain, "example.cx")
            self.assertIsNotNone(await endpoint_cache.get_fresh("cx", NOW))

    async def test_rdap_temp_failure_not_masked_by_missing_whois_profile(self):
        # 端点同时存在 RDAP 和 WHOIS（但无 cx Profile）时，RDAP 超时/连接失败应保留 TEMPORARY_FAILURE。
        for rdap_error in (
            TimeoutError("rdap timed out"),
            httpx.ConnectError("connection reset"),
        ):
            service = DomainLookupService(
                endpoint_provider=FakeEndpointProvider(
                    rdap_url="https://rdap.nic.cx/",
                    whois_server="whois.nic.cx",
                ),
                clients={
                    "rdap": FakeClient("rdap", "", error=rdap_error),
                    "whois": WhoisClient(),
                },
                parsers={"rdap": RdapParser(), "whois": ProfiledWhoisParser()},
                clock=lambda: NOW,
            )
            with self.assertRaises(LookupFailedError) as raised:
                await service.lookup("example.cx")
            self.assertEqual(
                DomainLookup._classify_error(raised.exception),
                LookupErrorCode.TEMPORARY_FAILURE,
            )

        # 端点同时存在 RDAP 和 WHOIS（但无 cx Profile）时，RDAP 非临时失败应归为 UNEXPECTED_RESPONSE。
        bad_json_service = DomainLookupService(
            endpoint_provider=FakeEndpointProvider(
                rdap_url="https://rdap.nic.cx/",
                whois_server="whois.nic.cx",
            ),
            clients={
                "rdap": FakeClient(
                    "rdap", "", error=ValueError("RDAP 响应不是有效的 JSON")
                ),
                "whois": WhoisClient(),
            },
            parsers={"rdap": RdapParser(), "whois": ProfiledWhoisParser()},
            clock=lambda: NOW,
        )
        with self.assertRaises(LookupFailedError) as raised:
            await bad_json_service.lookup("example.cx")
        self.assertEqual(
            DomainLookup._classify_error(raised.exception),
            LookupErrorCode.UNEXPECTED_RESPONSE,
        )

        # 仅有 WHOIS 且无对应 Profile 时，仍应返回 UNSUPPORTED。
        whois_only_service = DomainLookupService(
            endpoint_provider=FakeEndpointProvider(
                rdap_url=None,
                whois_server="whois.nic.cx",
            ),
            clients={
                "rdap": FakeClient("rdap", ""),
                "whois": WhoisClient(),
            },
            parsers={"rdap": RdapParser(), "whois": ProfiledWhoisParser()},
            clock=lambda: NOW,
        )
        with self.assertRaises(LookupFailedError) as raised:
            await whois_only_service.lookup("example.cx")
        self.assertEqual(
            DomainLookup._classify_error(raised.exception),
            LookupErrorCode.UNSUPPORTED,
        )


if __name__ == "__main__":
    unittest.main()
