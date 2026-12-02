"""Grouped Draft-to-Supported promotion (2026-12-01).

Source: dssa-lab-evidence/grouped-promotion-review/promotion-matrix.json
(first review: 96 variants in 39 components, 21 already supported, 70
promoted by group, 5 held). The panel hold closure (same day, revision 2)
promoted CyberPanel's apt variant and added an exact Ubuntu 24.04 aaPanel
variant ahead of the unchanged draft fallbacks (97 variants, 93 supported).
The 2026-12-02 exact-scope promotions add three supported variants:
100 variants, 96 supported, 4 held drafts. The held drafts keep the lab-only gate, and the platforms no
variant declares stay BLOCKED.
"""

import json
import shlex

from bridge.components import contracts
from tests.backend.test_component_definitions import jq_accepts
from tests.backend.test_components import DEFS, load
from tests.backend.test_journal_rollback import PLAN_A
from tests.backend.test_panels import PanelServer

HELD_DRAFTS = {
    ("aapanel", "apt-vendor-installer"),     # broad fallback; exact Debian 13 is supported
    ("aapanel", "dnf-vendor-installer"),     # broad fallback; exact AlmaLinux 10.3 and Rocky 10.2 supported
    ("cyberpanel", "dnf-vendor-installer"),  # broad fallback; exact AlmaLinux 10.3 supported
    ("mongodb", "debian12-vendor"),          # deferred: no Debian 12 lab run for its repository
}
PANELS = ("aapanel", "cyberpanel", "hestia", "cloudpanel", "cpanel", "plesk", "directadmin")
DEFAULT_HOST = {"apt": ("ubuntu", "24.04"), "dnf": ("almalinux", "10.0")}

# A representative host per promoted group (component, manager, os, version, variant).
PROMOTED = (
    # OS repositories, EPEL and system components.
    ("apache", "apt", "ubuntu", "24.04", "apt-os-repository"),
    ("apache", "dnf", "almalinux", "10.0", "dnf-os-repository"),
    ("certbot", "dnf", "rocky", "10.2", "dnf-epel"),
    ("mysql", "apt", "ubuntu", "26.04", "apt-ubuntu26"),
    ("mysql", "dnf", "rocky", "10.2", "dnf-os-repository"),
    ("nginx", "apt", "debian", "13", "apt-os-repository"),
    ("redis", "dnf", "almalinux", "10.3", "dnf-valkey"),
    ("swap", "apt", "ubuntu", "22.04", None),
    # Vendor repositories.
    ("caddy", "apt", "ubuntu", "26.04", "ubuntu26-vendor"),
    ("caddy", "dnf", "rocky", "10.2", "el10-vendor"),
    ("elasticsearch", "dnf", "almalinux", "10.0", "dnf-vendor"),
    ("opensearch", "apt", "ubuntu", "24.04", "apt-vendor"),
    ("mongodb", "apt", "ubuntu", "22.04", "ubuntu22-vendor"),
    ("openlitespeed", "apt", "ubuntu", "22.04", "ubuntu22-vendor"),
    ("openlitespeed", "apt", "debian", "13", "debian13-vendor"),
    ("openlitespeed", "dnf", "almalinux", "10.2", "el10-vendor"),
    ("php82", "dnf", "rocky", "10.2", "el10-remi"),
    ("php83", "apt", "ubuntu", "22.04", "ubuntu22-vendor"),
    ("php84", "apt", "ubuntu", "24.04", "ubuntu24-vendor"),
)
PROMOTED_PANELS = (
    ("cloudpanel", "apt"), ("hestia", "apt"), ("cpanel", "apt"), ("cpanel", "dnf"),
    ("plesk", "apt"), ("plesk", "dnf"), ("directadmin", "apt"), ("directadmin", "dnf"),
    ("cyberpanel", "apt"),
)
BLOCKED = (
    ("mongodb", "apt", "ubuntu", "26.04"), ("mongodb", "apt", "debian", "13"),
    ("php82", "apt", "ubuntu", "26.04"), ("php83", "apt", "ubuntu", "26.04"),
    ("php84", "apt", "ubuntu", "26.04"), ("mysql", "apt", "debian", "13"),
    ("caddy", "apt", "debian", "12"), ("caddy", "dnf", "rocky", "9.6"),
    ("openlitespeed", "dnf", "almalinux", "9.6"), ("openlitespeed", "apt", "debian", "12"),
    ("aapanel", "apt", "ubuntu", "20.04"), ("aapanel", "apt", "debian", "11"),
    ("aapanel", "dnf", "almalinux", "8.10"), ("aapanel", "dnf", "fedora", "43"),
)


def all_variants():
    for path in sorted(DEFS.glob("*.json")):
        data = json.loads(path.read_text())
        for variant in data["variants"]:
            yield data["id"], variant


def host_of(variant):
    """The first platform a variant declares (or the manager's default)."""
    os_list = variant["platform"].get("os")
    if os_list:
        return os_list[0]["id"], os_list[0]["versions"][0]
    return DEFAULT_HOST[variant["platform"]["package_manager"]]


class MatrixTests(PanelServer):

    def test_support_matches_the_matrix_for_all_100_variants(self):
        seen = {(c, v["variant_id"]): v["support"] for c, v in all_variants()}
        self.assertEqual(len(seen), 100)
        self.assertEqual(len({c for c, _ in seen}), 39)
        self.assertEqual({k for k, s in seen.items() if s == "draft"}, HELD_DRAFTS)
        self.assertEqual(sum(s == "supported" for s in seen.values()), 96)
        # The aaPanel exact-build variants (adapter allowlist unchanged).
        for variant in ("ubuntu2404-vendor-installer", "almalinux103-vendor-installer"):
            self.assertEqual(seen[("aapanel", variant)], "supported", variant)
        self.assertEqual(seen[("cyberpanel", "apt-vendor-installer")], "supported")

    def test_python_and_bash_validators_accept_every_definition(self):
        for path in sorted(DEFS.glob("*.json")):
            with self.subTest(definition=path.stem):
                data = json.loads(path.read_text())
                contracts.parse_component_definition(data, expected_id=path.stem)
                self.assertTrue(jq_accepts(data))

    def test_validators_still_reject_an_unknown_support_level(self):
        data = load("nginx")
        data["variants"][0]["support"] = "promoted"
        with self.assertRaises(contracts.DefinitionError):
            contracts.parse_component_definition(data, expected_id="nginx")
        self.assertFalse(jq_accepts(data))


class PlanTests(PanelServer):

    def plan_on(self, component, manager, os_id, version):
        self.os(os_id, version)
        return self.plan_with(component, manager)

    def test_promoted_groups_plan_install_install(self):
        for component, manager, os_id, version, variant in PROMOTED:
            with self.subTest(component=component, os=os_id, version=version):
                entry = self.plan_on(component, manager, os_id, version)
                if variant is not None:
                    self.assertEqual(entry["variant_id"], variant)
                self.assertEqual((entry["support"], entry["decision"], entry["action"]),
                                 ("supported", "INSTALL", "INSTALL"), entry["reasons"])
                self.assertNotIn("draft", " ".join(entry["reasons"]).lower())

    def test_every_supported_variant_plans_install_on_its_first_platform(self):
        for component, variant in all_variants():
            if variant["support"] != "supported" or component in PANELS:
                continue
            os_id, version = host_of(variant)
            with self.subTest(component=component, variant=variant["variant_id"]):
                entry = self.plan_on(component, variant["platform"]["package_manager"], os_id, version)
                self.assertEqual((entry["support"], entry["action"]), ("supported", entry["decision"]),
                                 entry["reasons"])

    def test_promoted_panels_install_on_a_fresh_server_and_stay_irreversible(self):
        for panel, manager in PROMOTED_PANELS:
            variant = next(v for v in load(panel)["variants"] if v["platform"]["package_manager"] == manager)
            with self.subTest(panel=panel, manager=manager):
                self.write("packages.json", {"base-files": "1.0"})
                entry = self.plan_on(panel, manager, *host_of(variant))
                self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                                 (variant["variant_id"], "supported", "INSTALL", "INSTALL"), entry["reasons"])
                self.assertTrue(any("Not reversible" in r for r in entry["reasons"]))
                # Still a fresh-server-only install.
                self.write("packages.json", {"base-files": "1.0", "nginx": "1.24"})
                entry = self.plan_with(panel, manager)
                self.assertEqual(entry["decision"], "BLOCKED", entry["reasons"])

    def test_held_drafts_still_plan_review(self):
        for component, variant_id in sorted(HELD_DRAFTS):
            variant = next(v for v in load(component)["variants"] if v["variant_id"] == variant_id)
            os_id, version = host_of(variant)
            if (component, os_id, version) == ("aapanel", "almalinux", "10"):
                version = "10.0"  # 10.3 selects the supported exact-build variant
            with self.subTest(component=component, variant=variant_id):
                entry = self.plan_on(component, variant["platform"]["package_manager"], os_id, version)
                self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                                 (variant_id, "draft", "INSTALL", "REVIEW"), entry["reasons"])

    def test_unsupported_combinations_stay_blocked(self):
        for component, manager, os_id, version in BLOCKED:
            with self.subTest(component=component, os=os_id, version=version):
                entry = self.plan_on(component, manager, os_id, version)
                self.assertEqual(entry["decision"], "BLOCKED", entry["reasons"])
                self.assertIsNone(entry["variant_id"])

    def test_el10_parallel_php_still_needs_review(self):
        self.write("packages.json", {"base-files": "1.0", "php8.4-common": "8.4.27"})
        entry = self.plan_on("php", "dnf", "almalinux", "10.0")
        self.assertEqual(entry["decision"], "REVIEW")
        self.assertIn("Conflicting package requires review: php8.4-common", entry["reasons"])


class RemovalTests(PanelServer):

    def test_a_promoted_panel_still_cannot_be_removed(self):
        self.serve("hestia")
        code, _, run = self.install("hestia", "apt")
        self.assertEqual(code, 0, run.stderr)
        record = self.bash("dssa_record_read").stdout
        result = self.bash(f"plan_remove_component {shlex.quote(json.dumps(load('hestia')))} apt "
                           f"{shlex.quote(record)} '[\"hestia\"]'")
        entry = json.loads(result.stdout)
        self.assertEqual(entry["action"], "BLOCKED")
        self.assertIn("Reinstall the OS or restore the VM snapshot", entry["reasons"][0])


class HeldDraftApplyTests(PanelServer):

    def test_held_drafts_are_refused_without_allow_draft(self):
        for component, variant_id in sorted(HELD_DRAFTS):
            variant = next(v for v in load(component)["variants"] if v["variant_id"] == variant_id)
            manager = variant["platform"]["package_manager"]
            with self.subTest(component=component, variant=variant_id):
                self.setUp()  # a fresh server and transaction for each
                self.os(*host_of(variant))
                self.configure(manager)
                before = self.read("packages.json")
                result = self.bash(f"""
begin_transaction {PLAN_A} {manager} '[]' || exit 90
apply_component {PLAN_A} {manager} {shlex.quote(json.dumps(load(component)))} {variant_id}""")
                self.assertNotIn(result.returncode, (0, 90), result.stderr)
                self.assertIn(f"Variant {variant_id} is a draft; installation is not allowed.", result.stderr)
                self.assertEqual(self.read("packages.json"), before)
                self.assertFalse((self.state / "installer_args.txt").exists(), "no vendor installer ran")
