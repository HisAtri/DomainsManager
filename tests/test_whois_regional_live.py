from datetime import UTC, datetime

import pytest

from domainsmanager_lookup._internal.models.response import RawLookupResponse
from domainsmanager_lookup._internal.normalization.domain import DomainNormalizer
from domainsmanager_lookup._internal.parsers.whois import ProfiledWhoisParser
from domainsmanager_lookup._internal.whois_profiles.defaults import (
    build_default_whois_registry,
)
from domainsmanager_lookup._internal.whois_profiles.models import WhoisResponseStatus


@pytest.mark.parametrize(
    ("domain", "body", "year", "nameserver"),
    [
        (
            "nic.lv",
            "[Domain]\nDomain: nic.lv\nStatus: active\n[Nservers]\nNserver: -\n[Whois]\nUpdated: 2026-12-28T12:12:38+00:00",
            None,
            None,
        ),
        (
            "register.bg",
            "DOMAIN NAME: register.bg (register.bg)\nregistration status: busy, active\n\nNAME SERVER INFORMATION:\nns.digsys.bg\nns.register.bg 192.0.2.1\n\nDNSSEC: active",
            None,
            "ns.digsys.bg",
        ),
        (
            "monic.mo",
            "Domain Name: monic.mo\nRecord created on 1993-01-01 08:00:00\nRecord expires on 2027-12-31\n\nDomain name servers:\n -----\nns1.monic.mo\nns2.monic.mo\n",
            1993,
            "ns1.monic.mo",
        ),
        (
            "nic.md",
            "Domain name: nic.md\nDomain state: OK\nRegistered on: 1998-09-05\nExpires on: 2030-09-05\nNameServer: annabel.ns.cloudflare.com\nDNSSEC: active",
            1998,
            "annabel.ns.cloudflare.com",
        ),
        (
            "nic.ci",
            "Domain Name: nic.ci\nCreation Date: 2016-06-17T04:00:00Z\nName Server: ns1.desec.io\nDNSSEC: signedDelegation",
            2016,
            "ns1.desec.io",
        ),
        (
            "marnet.mk",
            "domain: marnet.mk\nregistrar: MARNET-REG\nregistered: 22.05.2008 14:00:00\nchanged: 13.08.2023 16:38:49\nexpire: 22.05.2032\n\nnsset: MARNET-NS15031\nnserver: dns.marnet.mk (185.162.192.33)",
            2008,
            "dns.marnet.mk",
        ),
        (
            "nic.mc",
            "Domain: NIC.MC\nStatus: ACTIVE\nDNSSEC: Signed\nRegistrar: NIC Monaco\nnserver: ns1.nic.mc\nCreated: 2007-01-08T11:06:00Z\nExpires on: 2027-01-08\nLast update: 2026-01-08T00:10:01Z",
            2007,
            "ns1.nic.mc",
        ),
        (
            "nic.bo",
            "Dominio: nic.bo\nFecha de registro: 2004-11-19\nFecha de vencimiento: 2030-12-31\n\nwhois.nic.bo solo acepta consultas con dominios .bo",
            2004,
            None,
        ),
        (
            "nic.sm",
            "Domain Name: nic.sm\nRegistration date: 07/03/2000\nStatus: Active\n\nDNS Servers:\ndns.omniway.sm\ndns.intelcom.sm\n",
            2000,
            "dns.omniway.sm",
        ),
        (
            "nic.tc",
            "Domain Name: nic.tc\nCreation Date: 1998-08-26T04:00:00.0Z\nSponsoring Registrar: NICTC Internal\nName Server: ns1.nic.tc\nDNSSEC: unsigned",
            1998,
            "ns1.nic.tc",
        ),
    ],
)
def test_registered_live_response(domain, body, year, nameserver):
    result = parse(domain, body)
    assert result.status == WhoisResponseStatus.FOUND
    assert result.info.domain == domain
    assert (
        result.info.dates.registered_at.year
        if result.info.dates.registered_at
        else None
    ) == year
    assert (
        (nameserver in result.info.nameservers)
        if nameserver
        else not result.info.nameservers
    )
    if domain == "nic.lv":
        assert result.info.dates.updated_at is None
    if domain == "nic.sm":
        assert result.info.dates.registered_at.month == 3


@pytest.mark.parametrize(
    ("suffix", "body"),
    [
        ("lv", "[Domain]\nDomain: example.lv\nStatus: free"),
        ("bg", "DOMAIN NAME: example.bg (example.bg)\nregistration status: available"),
        ("mo", "No match for example.mo"),
        ("xn--mix891f", "No match for example.xn--mix891f"),
        ("md", "No entries found [ No match for ]"),
        (
            "ci",
            "Domain Name: example.ci\nThe queried object does not exist: No Object Found",
        ),
        ("mk", "%ERROR:101: no entries found"),
        ("mc", ">> No data found for domain : example.mc"),
        ("sm", "No entries found."),
        ("tc", "Domain Name: example.tc\nDomain Status: No Object Found"),
    ],
)
def test_not_found_live_response(suffix, body):
    assert parse("example." + suffix, body).status == WhoisResponseStatus.NOT_FOUND


def test_bo_ambiguous_response_is_not_not_found():
    assert (
        parse(
            "example.bo", "whois.nic.bo solo acepta consultas con dominios .bo"
        ).status
        == WhoisResponseStatus.UNKNOWN
    )


def parse(name, body):
    domain = DomainNormalizer().normalize(name)
    now = datetime(2026, 12, 28, tzinfo=UTC)
    response = RawLookupResponse(
        domain=domain.registrable_domain,
        protocol="whois",
        endpoint="whois.example",
        body=body,
        fetched_at=now,
        expires_at=now,
    )
    return ProfiledWhoisParser(build_default_whois_registry()).parse_result(
        response, domain
    )


def test_ee_live_sections_keep_domain_fields_separate():
    result = parse(
        "internet.ee",
        """Domain:
name: internet.ee
status: ok (paid and in zone)
registered: 2010-08-10 16:43:38 +03:00
changed: 2025-05-29 09:38:39 +03:00
expire: 2030-02-05
outzone:
delete:

Registrant:
name: Example registrant
changed: 2024-01-01 10:00:00 +02:00

Registrar:
name: Zone Media OÜ
phone:
url: http://www.zone.ee
changed: 2020-07-01 13:55:58 +03:00

Name servers:
nserver: b.tld.ee
empty:
nserver: c.tld.ee
changed: 2019-11-07 12:33:55 +02:00
""",
    )
    assert result.status == WhoisResponseStatus.FOUND
    assert result.info.domain == "internet.ee"
    assert result.info.registrar.name == "Zone Media OÜ"
    assert result.info.dates.registered_at == datetime(
        2010, 8, 10, 13, 43, 38, tzinfo=UTC
    )
    assert result.info.dates.registered_at.tzinfo is UTC
    assert result.info.dates.updated_at.year == 2025
    assert result.info.dates.expires_at.year == 2030
    assert result.info.nameservers == ["b.tld.ee", "c.tld.ee"]


def test_ee_live_not_found():
    assert (
        parse(
            "example.ee",
            "\nDomain not found\n\nEstonia .ee Top Level Domain WHOIS server\n",
        ).status
        == WhoisResponseStatus.NOT_FOUND
    )


def test_macao_idn_live_response_and_query():
    name = "xn--tfrxfu2p.xn--mix891f"
    domain = DomainNormalizer().normalize("勞力士.澳門")
    profile = build_default_whois_registry().resolve(domain)
    assert profile.key == "mo"
    assert profile.query_strategy.build_query(domain) == (name + "\r\n").encode("ascii")
    result = parse(
        name,
        """Domain Name: 勞力士.澳門
Domain Name(Punycode): xn--tfrxfu2p.xn--mix891f

Record created on 2018-02-22 20:58:54.403105
Record expires on 2030-02-22

Domain name servers:
 -----------------------------------------------------
dns1.p06.nsone.net
dns2.p06.nsone.net
""",
    )
    assert result.status == WhoisResponseStatus.FOUND
    assert result.info.domain == name
    assert result.info.dates.registered_at == datetime(
        2018, 2, 22, 20, 58, 54, 403105, tzinfo=UTC
    )
    assert result.info.dates.expires_at.year == 2030
    assert result.info.nameservers == ["dns1.p06.nsone.net", "dns2.p06.nsone.net"]
