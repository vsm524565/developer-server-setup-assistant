"""aaPanel promotion on AlmaLinux 10.3 only (proposal, 2026-11-30).

Evidence: the visible Web UI acceptance at 10d739e on DSSA-Alma10
(plan 4a3e393b, operator login, owner-only Secret Share reveal, second-user
isolation, zero leaks) and the Claude lab run (plan 049dc3cb). The exact
release is matched before the draft EL fallback; every other release keeps
its draft variant or stays blocked. The installer disclosure, the typed
host-change acceptance and the access adapter's build allowlist still apply.
"""

import json
import shlex

from bridge.components import contracts
from tests.backend.test_components import load
from tests.backend.test_journal_rollback import PLAN_A
from tests.backend.test_panels import PanelServer

PROMOTED = "almalinux103-vendor-installer"
FALLBACK = "dnf-vendor-installer"
DRAFT = (
    ("dnf", "almalinux", "10"), ("dnf", "almalinux", "10.0"), ("dnf", "almalinux", "10.2"),
    ("dnf", "almalinux", "10.4"), ("dnf", "almalinux", "10.30"), ("dnf", "almalinux", "9.6"),
    ("dnf", "rocky", "10.3"), ("dnf", "rocky", "10.2"), ("dnf", "rocky", "9.6"),
)
APT_DRAFT = (("ubuntu", "22.04"), ("ubuntu", "24.04"), ("ubuntu", "26.04"), ("debian", "12"), ("debian", "13"))
BLOCKED = (("dnf", "almalinux", "8.10"), ("dnf", "rocky", "8.10"), ("dnf", "fedora", "10.3"),
           ("apt", "ubuntu", "20.04"), ("apt", "debian", "11"))


class AlmaLinux103PlanTests(PanelServer):

    def entry(self, manager, os_id, version):
        self.os(os_id, version)
        return self.plan_with("aapanel", manager)

    def test_almalinux_10_3_plans_the_supported_exact_release(self):
        entry = self.entry("dnf", "almalinux", "10.3")
        self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                         (PROMOTED, "supported", "INSTALL", "INSTALL"), entry["reasons"])
        self.assertNotIn("draft", " ".join(entry["reasons"]))
        disclosure = load("aapanel")["variants"][2]["install_disclosure"]
        self.assertEqual(entry["details"], {"panel": "aapanel", "reversible": False, "disclosure": disclosure})
        self.assertTrue(any("Not reversible" in r for r in entry["reasons"]))

    def test_neighbouring_el_releases_keep_the_draft_fallback(self):
        for manager, os_id, version in DRAFT:
            with self.subTest(os=os_id, version=version):
                entry = self.entry(manager, os_id, version)
                self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                                 (FALLBACK, "draft", "INSTALL", "REVIEW"), entry["reasons"])

    def test_apt_releases_are_unchanged(self):
        for os_id, version in APT_DRAFT:
            with self.subTest(os=os_id, version=version):
                entry = self.entry("apt", os_id, version)
                self.assertEqual((entry["variant_id"], entry["support"], entry["action"]),
                                 ("apt-vendor-installer", "draft", "REVIEW"), entry["reasons"])

    def test_unlisted_releases_stay_blocked(self):
        for manager, os_id, version in BLOCKED:
            with self.subTest(os=os_id, version=version):
                entry = self.entry(manager, os_id, version)
                self.assertEqual(entry["decision"], "BLOCKED")
                self.assertIsNone(entry["variant_id"])


class AlmaLinux103DefinitionTests(PanelServer):

    def test_the_promoted_variant_matches_the_fallback_apart_from_scope(self):
        variants = {v["variant_id"]: v for v in load("aapanel")["variants"]}
        ids = list(variants)
        self.assertEqual(ids, ["apt-vendor-installer", PROMOTED, FALLBACK])
        promoted, fallback = dict(variants[PROMOTED]), dict(variants[FALLBACK])
        self.assertEqual(promoted.pop("platform")["os"], [{"id": "almalinux", "versions": ["10.3"]}])
        self.assertEqual(fallback.pop("platform")["os"],
                         [{"id": "almalinux", "versions": ["9", "10"]}, {"id": "rocky", "versions": ["9", "10"]}])
        self.assertEqual((promoted.pop("support"), fallback.pop("support")), ("supported", "draft"))
        promoted.pop("variant_id"), fallback.pop("variant_id")
        self.assertEqual(promoted, fallback, "same steps, hooks, requirements and disclosure")
        self.assertEqual(variants["apt-vendor-installer"]["support"], "draft")

    def test_both_validators_accept_the_definition(self):
        definition = load("aapanel")
        contracts.parse_component_definition(definition, expected_id="aapanel")
        result = self.bash(f"validate_component_definition {shlex.quote(json.dumps(definition))}")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_draft_fallback_is_still_refused_at_apply(self):
        self.os("almalinux", "10.2")
        self.configure("dnf")
        result = self.bash(f"""
begin_transaction {PLAN_A} dnf '[]' || exit 90
apply_component {PLAN_A} dnf {shlex.quote(json.dumps(load("aapanel")))} {FALLBACK}""")
        self.assertNotIn(result.returncode, (0, 90), result.stderr)
        self.assertIn(f"Variant {FALLBACK} is a draft; installation is not allowed.", result.stderr)
