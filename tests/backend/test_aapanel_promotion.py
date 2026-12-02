"""aaPanel promotion: exact verified releases only.

AlmaLinux 10.3 (2026-11-30): the visible Web UI acceptance at 10d739e on
DSSA-Alma10 (plan 4a3e393b, operator login, owner-only Secret Share reveal,
second-user isolation, zero leaks) and the Claude lab run (plan 049dc3cb).

Ubuntu 24.04 (panel hold closure, 2026-12-01): the first enabled DSSA Apply
(plan 50264ace: exit 0, installer output suppressed, access applied,
loopback HTTPS page verified, 0 credential matches) and the operator's hand
login (docs/design/aapanel-vendor-interface.md). Its variant carries an apt
host-change disclosure limited to what was observed there.

Debian 13 and Rocky 10.2 were promoted after report/reveal/login acceptance on 2026-12-02.
Exact releases are matched before the draft fallbacks. Ubuntu 22.04/26.04,
Debian 12 and other unpromoted EL releases keep their draft variant until their
own checks; unlisted releases stay blocked. The installer disclosures, the
typed host-change acceptance and the access adapter's build allowlist still
apply, and every supported release is on that allowlist.
"""

import json
import re
import shlex
from pathlib import Path

from bridge.components import contracts
from tests.backend.test_components import load
from tests.backend.test_journal_rollback import PLAN_A
from tests.backend.test_panels import PanelServer

PROMOTED = "almalinux103-vendor-installer"
UBUNTU24 = "ubuntu2404-vendor-installer"
APT_FALLBACK = "apt-vendor-installer"
FALLBACK = "dnf-vendor-installer"
DRAFT = (
    ("dnf", "almalinux", "10"), ("dnf", "almalinux", "10.0"), ("dnf", "almalinux", "10.2"),
    ("dnf", "almalinux", "10.4"), ("dnf", "almalinux", "10.30"), ("dnf", "almalinux", "9.6"),
    ("dnf", "rocky", "10.3"), ("dnf", "rocky", "9.6"),
)
APT_DRAFT = (("ubuntu", "22.04"), ("ubuntu", "26.04"), ("debian", "12"))
BLOCKED = (("dnf", "almalinux", "8.10"), ("dnf", "rocky", "8.10"), ("dnf", "fedora", "10.3"),
           ("apt", "ubuntu", "20.04"), ("apt", "debian", "11"))
HOOKS = Path(__file__).resolve().parents[2] / "backend/linux/engine/hooks/components.sh"


def allowlisted_builds():
    """{(os id, VERSION_ID)} in _aapanel_verified_builds."""
    body = re.search(r"_aapanel_verified_builds\(\) \{(.*?)\n\}", HOOKS.read_text(), re.S).group(1)
    return {tuple(line.split()[:2]) for line in re.findall(r'"([^"]+)"', body)}


class AlmaLinux103PlanTests(PanelServer):

    def entry(self, manager, os_id, version):
        self.os(os_id, version)
        return self.plan_with("aapanel", manager)

    def test_almalinux_10_3_plans_the_supported_exact_release(self):
        entry = self.entry("dnf", "almalinux", "10.3")
        self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                         (PROMOTED, "supported", "INSTALL", "INSTALL"), entry["reasons"])
        self.assertNotIn("draft", " ".join(entry["reasons"]))
        disclosure = next(v for v in load("aapanel")["variants"] if v["variant_id"] == PROMOTED)["install_disclosure"]
        self.assertEqual(entry["details"], {"panel": "aapanel", "reversible": False, "disclosure": disclosure})
        self.assertTrue(any("Not reversible" in r for r in entry["reasons"]))

    def test_ubuntu_24_04_plans_its_supported_exact_release(self):
        entry = self.entry("apt", "ubuntu", "24.04")
        self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                         (UBUNTU24, "supported", "INSTALL", "INSTALL"), entry["reasons"])
        self.assertNotIn("draft", " ".join(entry["reasons"]).lower())
        disclosure = load("aapanel")["variants"][0]["install_disclosure"]
        self.assertEqual(entry["details"], {"panel": "aapanel", "reversible": False, "disclosure": disclosure})
        self.assertTrue(any("Not reversible" in r for r in entry["reasons"]))

    def test_neighbouring_el_releases_keep_the_draft_fallback(self):
        for manager, os_id, version in DRAFT:
            with self.subTest(os=os_id, version=version):
                entry = self.entry(manager, os_id, version)
                self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                                 (FALLBACK, "draft", "INSTALL", "REVIEW"), entry["reasons"])

    def test_other_apt_releases_keep_the_draft_fallback(self):
        for os_id, version in APT_DRAFT:
            with self.subTest(os=os_id, version=version):
                entry = self.entry("apt", os_id, version)
                self.assertEqual((entry["variant_id"], entry["support"], entry["action"]),
                                 (APT_FALLBACK, "draft", "REVIEW"), entry["reasons"])

    def test_unlisted_releases_stay_blocked(self):
        for manager, os_id, version in BLOCKED:
            with self.subTest(os=os_id, version=version):
                entry = self.entry(manager, os_id, version)
                self.assertEqual(entry["decision"], "BLOCKED")
                self.assertIsNone(entry["variant_id"])


class AlmaLinux103DefinitionTests(PanelServer):

    def test_the_exact_variants_match_their_fallbacks_apart_from_scope(self):
        variants = {v["variant_id"]: v for v in load("aapanel")["variants"]}
        self.assertEqual(list(variants), [UBUNTU24, "debian13-vendor-installer", APT_FALLBACK, PROMOTED, "rocky102-vendor-installer", FALLBACK])
        promoted, fallback = dict(variants[PROMOTED]), dict(variants[FALLBACK])
        self.assertEqual(promoted.pop("platform")["os"], [{"id": "almalinux", "versions": ["10.3"]}])
        self.assertEqual(fallback.pop("platform")["os"],
                         [{"id": "almalinux", "versions": ["9", "10"]}, {"id": "rocky", "versions": ["9", "10"]}])
        self.assertEqual((promoted.pop("support"), fallback.pop("support")), ("supported", "draft"))
        promoted.pop("variant_id"), fallback.pop("variant_id")
        self.assertEqual(promoted, fallback, "same steps, hooks, requirements and disclosure")
        ubuntu, apt = dict(variants[UBUNTU24]), dict(variants[APT_FALLBACK])
        self.assertEqual(ubuntu.pop("platform")["os"], [{"id": "ubuntu", "versions": ["24.04"]}])
        self.assertEqual(apt.pop("platform")["os"], [{"id": "ubuntu", "versions": ["22.04", "24.04", "26.04"]},
                                                     {"id": "debian", "versions": ["12", "13"]}])
        self.assertEqual((ubuntu.pop("support"), apt.pop("support")), ("supported", "draft"))
        self.assertTrue(ubuntu.pop("install_disclosure").startswith("Observed on Ubuntu 24.04: ufw"))
        self.assertNotIn("install_disclosure", apt, "the draft fallback is unchanged")
        ubuntu.pop("variant_id"), apt.pop("variant_id")
        self.assertEqual(ubuntu, apt, "same steps, hooks and requirements")

    def test_every_supported_release_is_on_the_access_adapter_allowlist(self):
        supported = set()
        for variant in load("aapanel")["variants"]:
            if variant["support"] == "supported":
                for entry in variant["platform"]["os"]:
                    for version in entry["versions"]:
                        self.assertTrue(version == "13" if entry["id"] == "debian" else "." in version)
                        supported.add((entry["id"], version))
        self.assertEqual(supported, {("ubuntu", "24.04"), ("almalinux", "10.3"), ("debian", "13"), ("rocky", "10.2")})
        self.assertLessEqual(supported, allowlisted_builds())

    def test_both_validators_accept_the_definition(self):
        definition = load("aapanel")
        contracts.parse_component_definition(definition, expected_id="aapanel")
        result = self.bash(f"validate_component_definition {shlex.quote(json.dumps(definition))}")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_draft_fallbacks_are_still_refused_at_apply(self):
        for manager, os_id, version, variant in (("dnf", "almalinux", "10.2", FALLBACK),
                                                 ("apt", "debian", "12", APT_FALLBACK)):
            with self.subTest(variant=variant):
                self.setUp()
                self.os(os_id, version)
                self.configure(manager)
                result = self.bash(f"""
begin_transaction {PLAN_A} {manager} '[]' || exit 90
apply_component {PLAN_A} {manager} {shlex.quote(json.dumps(load("aapanel")))} {variant}""")
                self.assertNotIn(result.returncode, (0, 90), result.stderr)
                self.assertIn(f"Variant {variant} is a draft; installation is not allowed.", result.stderr)
