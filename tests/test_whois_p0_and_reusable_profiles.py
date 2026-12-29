import unittest
from datetime import UTC, datetime

from domainsmanager_lookup._internal.models.response import RawLookupResponse
from domainsmanager_lookup._internal.normalization.domain import DomainNormalizer
from domainsmanager_lookup._internal.parsers.whois import ProfiledWhoisParser
from domainsmanager_lookup._internal.whois_profiles.defaults import (
    build_default_whois_registry,
)
from domainsmanager_lookup._internal.whois_profiles.models import WhoisResponseStatus

NOW = datetime(2026, 12, 26, tzinfo=UTC)


class P0AndReusableWhoisProfileTests(unittest.TestCase):
    def setUp(self):
        self.registry = build_default_whois_registry()
        self.parser = ProfiledWhoisParser(self.registry)
        self.normalizer = DomainNormalizer()

    def parse(self, domain_name: str, endpoint: str, body: str):
        domain = self.normalizer.normalize(domain_name)
        return self.parser.parse_result(
            RawLookupResponse(
                domain=domain.registrable_domain,
                protocol="whois",
                endpoint=endpoint,
                body=body,
                fetched_at=NOW,
                expires_at=NOW,
            ),
            domain,
        )

    def test_jp_query_and_both_generic_and_organizational_formats(self):
        domain = self.normalizer.normalize("jprs.jp")
        profile = self.registry.resolve(domain)
        self.assertEqual(profile.query_strategy.build_query(domain), b"jprs.jp/e\r\n")

        generic = self.parse(
            "jprs.jp",
            "whois.jprs.jp",
            """Domain Information:
[Domain Name]                   JPRS.JP
[Name Server]                   ns1.jprs.jp
[Name Server]                   ns2.jprs.jp
[Signing Key]                   7240 8 2 (
                                E147A85589E24FE0DBB5980C73501B5D )
[Created on]                    2001/02/02
[Expires on]                    2027/02/28
[Status]                        Active
[Last Updated]                  2026/03/01 01:05:03 (JST)
""",
        )
        self.assertEqual(generic.status, WhoisResponseStatus.FOUND)
        self.assertEqual(generic.info.domain, "jprs.jp")
        self.assertEqual(generic.info.dates.registered_at.year, 2001)
        self.assertEqual(generic.info.dates.expires_at.year, 2027)
        self.assertEqual(
            generic.info.dates.updated_at,
            datetime(2026, 2, 28, 16, 5, 3, tzinfo=UTC),
        )
        self.assertIs(generic.info.dates.updated_at.tzinfo, UTC)
        self.assertTrue(generic.info.dnssec.enabled)
        self.assertEqual(generic.info.nameservers, ["ns1.jprs.jp", "ns2.jprs.jp"])

        org = self.parse(
            "google.co.jp",
            "whois.jprs.jp",
            """Domain Information:
a. [Domain Name]                GOOGLE.CO.JP
p. [Name Server]                ns1.google.com
p. [Name Server]                ns2.google.com
s. [Signing Key]
[State]                         Connected (2027/03/31)
[Registered Date]               2001/03/22
[Last Update]                   2026/04/01 01:02:00 (JST)
""",
        )
        self.assertEqual(org.status, WhoisResponseStatus.FOUND)
        self.assertEqual(org.info.domain, "google.co.jp")
        self.assertEqual(org.info.dates.registered_at.year, 2001)
        self.assertEqual(org.info.dates.expires_at.year, 2027)
        self.assertEqual(org.info.dates.expires_at.month, 3)
        self.assertFalse(org.info.dnssec.enabled)

    def test_block_and_custom_date_p0_profiles(self):
        # .be
        be = self.parse(
            "google.be",
            "whois.dns.be",
            """Domain:\tgoogle.be
Status:\tNOT AVAILABLE
Registered:\tTue Dec 12 2000
Registrar:
\tName:\tMarkmonitor Inc.
\tWebsite:\thttps://www.markmonitor.com
Nameservers:
\tns1.google.com
\tns2.google.com
Flags:
\tclientTransferProhibited
""",
        )
        self.assertEqual(be.status, WhoisResponseStatus.FOUND)
        self.assertEqual(be.info.registrar.name, "Markmonitor Inc.")
        self.assertEqual(be.info.dates.registered_at.year, 2000)
        self.assertEqual(be.info.nameservers, ["ns1.google.com", "ns2.google.com"])

        # .at
        at = self.parse(
            "nic.at",
            "whois.nic.at",
            """domain:            nic.at
nserver:           ns1.nic.at
changed:           20200427 16:03:40
registered:        20030610 00:00:00
DNSSEC:            Signed
""",
        )
        self.assertEqual(at.status, WhoisResponseStatus.FOUND)
        self.assertEqual(at.info.dates.registered_at.year, 2003)
        self.assertEqual(at.info.dates.updated_at.year, 2020)
        self.assertTrue(at.info.dnssec.enabled)

        # .cl
        cl = self.parse(
            "nic.cl",
            "whois.nic.cl",
            """Registrar name: NIC Chile
Registrar URL: https://www.nic.cl
Creation date: 1997-08-29 00:00:00 CLST
Expiration date: 2030-02-08 21:00:00 CLST
Name server: a.nic.cl (190.124.27.10)
""",
        )
        self.assertEqual(cl.status, WhoisResponseStatus.FOUND)
        self.assertEqual(cl.info.dates.expires_at.year, 2030)
        self.assertEqual(
            cl.info.dates.expires_at,
            datetime(2030, 2, 9, 0, 0, tzinfo=UTC),
        )
        self.assertIs(cl.info.dates.expires_at.tzinfo, UTC)
        self.assertEqual(cl.info.nameservers, ["a.nic.cl"])

        # .tr
        tr = self.parse(
            "google.com.tr",
            "whois.trabis.gov.tr",
            """** Domain Name: google.com.tr
Domain Status: Active
** Registrar:
Organization Name\t: Example Registrar
** Domain Servers:
ns1.google.com
ns2.google.com
** Additional Info:
Created on..............: 2001-Aug-23.
Expires on..............: 2027-Aug-22.
** Whois Server:
Last Update Time: 2026-12-25T23:31:40+03:00
""",
        )
        self.assertEqual(tr.status, WhoisResponseStatus.FOUND)
        self.assertEqual(tr.info.registrar.name, "Example Registrar")
        self.assertEqual(tr.info.dates.registered_at.year, 2001)
        self.assertEqual(tr.info.dates.expires_at.year, 2027)
        self.assertEqual(tr.info.nameservers, ["ns1.google.com", "ns2.google.com"])

        # .sk
        sk = self.parse(
            "sk-nic.sk",
            "whois.sk-nic.sk",
            """Domain:                       sk-nic.sk
Created:                      2003-06-10
Valid Until:                  2027-06-10
Updated:                      2026-06-04
Domain Status:                serverUpdateProhibited, serverDeleteProhibited
Nameserver:                   e.tld.sk
Nameserver:                   f.tld.sk

Registrar:                    EURO-0001
Organization:                 SK-NIC, a.s.
""",
        )
        self.assertEqual(sk.status, WhoisResponseStatus.FOUND)
        self.assertEqual(sk.info.registrar.name, "SK-NIC, a.s.")
        self.assertEqual(sk.info.dates.expires_at.year, 2027)
        self.assertEqual(len(sk.info.statuses), 2)

        # .il
        il = self.parse(
            "isoc.org.il",
            "whois.isoc.org.il",
            """domain:       isoc.org.il
nserver:      ns1.isoc.org.il
assigned:     11-01-1996
validity:     11-01-2029
DNSSEC:       signed
status:       Transfer Locked
""",
        )
        self.assertEqual(il.status, WhoisResponseStatus.FOUND)
        self.assertEqual(il.info.dates.registered_at.year, 1996)
        self.assertEqual(il.info.dates.expires_at.year, 2029)
        self.assertTrue(il.info.dnssec.enabled)

        # .edu
        edu = self.parse(
            "mit.edu",
            "whois.educause.edu",
            """Domain Name: MIT.EDU

Name Servers:
\tEUR5.AKAM.NET
\tUSW2.AKAM.NET

Domain record activated:    23-May-1985
Domain record last updated: 25-Jun-2026
Domain expires:             31-Jul-2027
""",
        )
        self.assertEqual(edu.status, WhoisResponseStatus.FOUND)
        self.assertEqual(edu.info.dates.registered_at.year, 1985)
        self.assertEqual(edu.info.dates.expires_at.year, 2027)
        self.assertEqual(edu.info.nameservers, ["eur5.akam.net", "usw2.akam.net"])

        # .gg & .je
        for dom, host in (("google.gg", "whois.gg"), ("google.je", "whois.je")):
            res = self.parse(
                dom,
                host,
                f"""Domain:
     {dom}
Domain Status:
     Active
Registrar:
     MarkMonitor Inc. (http://www.markmonitor.com)
Relevant dates:
     Registered on 30th April 2003 at 00:00:00.000
Name servers:
     ns1.google.com
     ns2.google.com
""",
            )
            self.assertEqual(res.status, WhoisResponseStatus.FOUND)
            self.assertEqual(res.info.registrar.name, "MarkMonitor Inc.")
            self.assertEqual(res.info.registrar.url, "http://www.markmonitor.com")
            self.assertEqual(res.info.dates.registered_at.year, 2003)
            self.assertEqual(res.info.nameservers, ["ns1.google.com", "ns2.google.com"])

        # .im
        im = self.parse(
            "google.im",
            "whois.nic.im",
            """Domain Name:\tgoogle.im
Expiry Date: 16/08/2027 23:59:39
Name Server:ns1.google.com.
""",
        )
        self.assertEqual(im.status, WhoisResponseStatus.FOUND)
        self.assertEqual(im.info.dates.expires_at.year, 2027)
        self.assertEqual(im.info.dates.expires_at.month, 8)
        self.assertEqual(im.info.nameservers, ["ns1.google.com"])

    def test_standard_kv_p0_profiles(self):
        # .se / .nu / .dk / .sa delegation DNSSEC & fields
        se = self.parse(
            "google.se",
            "whois.iis.se",
            """domain: google.se
created: 2003-08-27
modified: 2026-09-18
expires: 2027-10-20
nserver: ns1.google.com
dnssec: unsigned delegation
status: serverTransferProhibited
registrar: MarkMonitor Inc
""",
        )
        self.assertEqual(se.status, WhoisResponseStatus.FOUND)
        self.assertFalse(se.info.dnssec.enabled)
        self.assertEqual(se.info.dates.expires_at.year, 2027)

        dk = self.parse(
            "punktum.dk",
            "whois.punktum.dk",
            """Domain: punktum.dk
Registered: 2018-01-25
Expires: 2027-01-31
DNSSEC: Signed delegation
Status: Active
Hostname: auth01.ns.dk-hostmaster.dk
""",
        )
        self.assertEqual(dk.status, WhoisResponseStatus.FOUND)
        self.assertTrue(dk.info.dnssec.enabled)
        self.assertEqual(dk.info.nameservers, ["auth01.ns.dk-hostmaster.dk"])

        sa = self.parse(
            "nic.sa",
            "whois.nic.net.sa",
            """Domain Name: NIC.SA
Name Server: NS1.NIC.SA
DNSSEC: signedDelegation
""",
        )
        self.assertEqual(sa.status, WhoisResponseStatus.FOUND)
        self.assertTrue(sa.info.dnssec.enabled)

        ws = self.parse(
            "google.ws",
            "whois.website.ws",
            """Domain Name: GOOGLE.WS
Domain ID: D865CD29234E835CE040010AAB015FFF-GDI
Creation Date: 2002-03-03T18:00:26Z
Registrar Registration Expiration Date: 2027-03-04T00:00:26Z
Registrar: MarkMonitor Inc.
Name Server: ns1.google.com
DNSSEC: unsigned
""",
        )
        self.assertEqual(ws.status, WhoisResponseStatus.FOUND)
        self.assertEqual(ws.info.dates.expires_at.year, 2027)

        ie = self.parse(
            "google.ie",
            "whois.weare.ie",
            """Domain Name: google.ie
Registrar: Markmonitor Inc
Registrar IANA ID: not applicable
Creation Date: 2002-03-21T00:00:00Z
Registry Expiry Date: 2027-03-21T14:13:27Z
Name Server: ns1.google.com
""",
        )
        self.assertEqual(ie.status, WhoisResponseStatus.FOUND)
        self.assertEqual(ie.warnings, [])

    def test_all_p0_not_found_markers(self):
        cases = (
            ("probe.jp", "whois.jprs.jp", "No match!!\n"),
            ("probe.me", "whois.nic.me", "Domain not found.\n"),
            ("probe.se", "whois.iis.se", 'domain "probe.se" not found.\n'),
            ("probe.be", "whois.dns.be", "Domain:\tprobe.be\nStatus:\tAVAILABLE\n"),
            ("probe.at", "whois.nic.at", "% nothing found\n"),
            (
                "probe.dk",
                "whois.punktum.dk",
                "No entries found for the selected source.\n",
            ),
            ("probe.mx", "whois.mx", "No_Se_Encontro_El_Objeto/Object_Not_Found\n"),
            ("probe.nz", "whois.irs.net.nz", "Not found: probe.nz\n"),
            ("probe.cl", "whois.nic.cl", "probe.cl: no entries found.\n"),
            (
                "probe.com.tr",
                "whois.trabis.gov.tr",
                "No match found for probe.com.tr\n",
            ),
            ("probe.ie", "whois.weare.ie", "Not found: probe.ie\n"),
            ("probe.hu", "whois.nic.hu", "Nincs talalat / No match\n"),
            ("probe.sk", "whois.sk-nic.sk", "Domain not found.\n"),
            (
                "probe.my",
                "whois.mynic.my",
                ">>> Domain probe.my is available for registration\n",
            ),
            (
                "probe.co.il",
                "whois.isoc.org.il",
                "% No data was found to match the request criteria.\n",
            ),
            ("probe.ae", "whois.aeda.net.ae", "No Data Found\n"),
            ("probe.sa", "whois.nic.net.sa", "No Match for domain: probe.sa\n"),
            (
                "probe.edu",
                "whois.educause.edu",
                "The domain name you requested was not found in our database.\n",
            ),
            ("probe.gg", "whois.gg", "NOT FOUND\n"),
            ("probe.ac", "whois.nic.ac", "Domain not found.\n"),
            ("probe.im", "whois.nic.im", "The domain probe.im was not found.\n"),
            ("probe.je", "whois.je", "NOT FOUND\n"),
            ("probe.nu", "whois.iis.nu", 'domain "probe.nu" not found.\n'),
            (
                "probe.ws",
                "whois.website.ws",
                "The queried object does not exist: probe.ws.\n",
            ),
        )
        for dom, host, body in cases:
            with self.subTest(domain=dom):
                res = self.parse(dom, host, body)
                self.assertEqual(res.status, WhoisResponseStatus.NOT_FOUND)
                self.assertIsNone(res.info)

    def test_reusable_suffixes_resolve_to_existing_profiles(self):
        expected = {
            "example.中国": "cn",
            "example.中國": "cn",
            "example.香港": "hk",
            "example.台湾": "tw",
            "example.su": "ru",
            "example.рф": "ru",
            "example.ею": "eu",
            "example.ευ": "eu",
            "example.xn--h2brj9c": "in",
            "example.xn--45brj9c": "in",
            "example.xn--xkc2dl3a5ee0h": "in",
        }
        for dom, expected_key in expected.items():
            with self.subTest(domain=dom):
                nd = self.normalizer.normalize(dom)
                self.assertEqual(self.registry.resolve(nd).key, expected_key)

        su = self.parse(
            "google.su",
            "whois.tcinet.ru",
            """domain: GOOGLE.SU
nserver: ns1.beget.com.
state: REGISTERED, DELEGATED, VERIFIED
registrar: RUCENTER-SU
created: 2005-10-15T20:00:00Z
paid-till: 2027-10-15T21:00:00Z
""",
        )
        self.assertEqual(su.status, WhoisResponseStatus.FOUND)
        self.assertEqual(su.info.dates.expires_at.year, 2027)


if __name__ == "__main__":
    unittest.main()
