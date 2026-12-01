"""Local-fixture coverage for the Caddy Copr EL10 repository (supported 2026-12-01)."""
import copy
import json
import shlex
import unittest

from bridge.components import contracts
from tests.backend import test_components as components
from tests.backend import test_component_definitions as definitions
from tests.backend.test_journal_rollback import PLAN_A

BASE = "https://download.copr.fedorainfracloud.org/results/@caddy/caddy/"
FPR = "4A76F92FF6D40440F8FC4F36C52191B1D605147E"


class CaddyURLTests(unittest.TestCase):
    def test_url_acceptance_matches_both_validators(self):
        for field, good in (("baseurl", BASE + "epel-10-x86_64/"),
                            ("key_url", BASE + "pubkey.gpg"),
                            ("key_url", BASE + "pubkey.gpg?key=123")):
            with self.subTest(field=field, url=good):
                d = components.load("caddy")
                d["variants"][-1]["steps"][0][field] = good
                contracts.parse_component_definition(d, expected_id="caddy")
                self.assertTrue(definitions.jq_accepts(d))

    def test_unsafe_urls_remain_rejected_by_both_validators(self):
        for field in ("baseurl", "key_url"):
            for bad in ("http://example.com/@caddy", "https://user@example.com/key",
                        "https://example.com/key#fragment", "https://example.com/key;id",
                        "https://example.com/key\nmalicious", "https://example.com:443/key",
                        "https://example.com/key$(id)"):
                with self.subTest(field=field, url=bad):
                    d = copy.deepcopy(components.load("caddy"))
                    d["variants"][-1]["steps"][0][field] = bad
                    with self.assertRaises(contracts.DefinitionError):
                        contracts.parse_component_definition(d, expected_id="caddy")
                    self.assertFalse(definitions.jq_accepts(d))


class CaddyEL10Tests(components.ComponentServer):
    def apply_caddy(self, fingerprint):
        self.os("rocky", "10.2")
        self.configure("dnf")
        (self.state / "fingerprint").write_text(fingerprint + "\n")
        definition = shlex.quote(json.dumps(components.load("caddy")))
        return self.bash(f"""
begin_transaction {PLAN_A} dnf '[]' || exit 90
apply_component {PLAN_A} dnf {definition} el10-vendor true
""")

    def test_exact_copr_repo_and_checked_key_are_written(self):
        result = self.apply_caddy(FPR)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "etc/yum.repos.d/caddy.repo").read_text(),
                         "[caddy]\nname=caddy (managed by DSSA)\n"
                         f"baseurl={BASE}epel-10-x86_64/\nenabled=1\ngpgcheck=1\n"
                         "gpgkey=file:///etc/pki/rpm-gpg/caddy-copr.asc\n")
        self.assertEqual((self.root / "etc/pki/rpm-gpg/caddy-copr.asc").read_text(), "mock key\n")
        self.assertEqual(self.read("rpm_keys.json"), [f"gpg-pubkey-{FPR[-8:].lower()}-5a1b2c3d"])

    def test_wrong_fingerprint_refuses_without_writing_repo_or_key(self):
        result = self.apply_caddy("F" * 40)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("failed", result.stdout)
        self.assertFalse((self.root / "etc/yum.repos.d/caddy.repo").exists())
        self.assertFalse((self.root / "etc/pki/rpm-gpg/caddy-copr.asc").exists())
        self.assertFalse((self.state / "rpm_keys.json").exists(), "no key import occurred")

    def test_el10_releases_select_supported_install(self):
        for os_id in ("rocky", "almalinux"):
            for version in ("10", "10.0", "10.2", "10.3", "10.4"):
                with self.subTest(os=os_id, version=version):
                    self.os(os_id, version)
                    entry = self.plan("caddy", "dnf")
                    self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                                     ("el10-vendor", "supported", "INSTALL", "INSTALL"))
