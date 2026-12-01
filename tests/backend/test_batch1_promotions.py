"""Batch 1 support promotions from the Web UI beta (2026-11-30).

Evidence: docs/testing/webui-beta-release-handoff.md. The grouped
promotion (2026-12-01, grouped-promotion-review/promotion-matrix.json)
then promoted the former draft fallbacks below. Unlisted releases stay
blocked, and a remaining draft (MongoDB Debian 12) still installs only
when the plan explicitly allows drafts (lab targets).
"""

import json
import shlex

from tests.backend.test_components import ComponentServer, load
from tests.backend.test_journal_rollback import PLAN_A

# (component, manager, os, version) -> (variant, support, action)
SUPPORTED = (
    ("caddy", "apt", "ubuntu", "22.04", "ubuntu22-vendor"),
    ("caddy", "apt", "ubuntu", "24.04", "ubuntu24-vendor"),
    ("caddy", "apt", "debian", "13", "debian13-vendor"),
    ("mongodb", "apt", "ubuntu", "24.04", "ubuntu24-vendor"),
    ("php82", "apt", "ubuntu", "22.04", "ubuntu22-vendor"),
    ("php83", "apt", "ubuntu", "24.04", "ubuntu24-vendor"),
    ("php83", "apt", "debian", "13", "debian13-vendor"),
    ("php84", "apt", "ubuntu", "22.04", "ubuntu22-vendor"),
    ("php84", "apt", "debian", "13", "debian13-vendor"),
    ("openlitespeed", "dnf", "rocky", "10.2", "rocky102-vendor"),
    ("mysql", "apt", "ubuntu", "22.04", "apt-ubuntu"),
    ("mysql", "apt", "ubuntu", "24.04", "apt-ubuntu"),
    # Former draft fallbacks, promoted by the grouped promotion (2026-12-01).
    ("caddy", "apt", "ubuntu", "26.04", "ubuntu26-vendor"),
    ("caddy", "dnf", "rocky", "10.2", "el10-vendor"),
    ("mongodb", "apt", "ubuntu", "22.04", "ubuntu22-vendor"),
    ("php82", "apt", "ubuntu", "24.04", "ubuntu24-vendor"),
    ("php83", "apt", "ubuntu", "22.04", "ubuntu22-vendor"),
    ("php84", "apt", "ubuntu", "24.04", "ubuntu24-vendor"),
    ("php82", "dnf", "rocky", "10.2", "el10-remi"),
    ("openlitespeed", "dnf", "rocky", "10.3", "el10-vendor"),
    ("openlitespeed", "dnf", "rocky", "10", "el10-vendor"),
    ("openlitespeed", "dnf", "almalinux", "10.2", "el10-vendor"),
    ("openlitespeed", "apt", "ubuntu", "24.04", "ubuntu24-vendor"),
    ("mysql", "apt", "ubuntu", "26.04", "apt-ubuntu26"),
)
# Held by the grouped promotion: no Debian 12 lab run for its repository.
DRAFT = (
    ("mongodb", "apt", "debian", "12", "debian12-vendor"),
)
BLOCKED = (
    ("mysql", "apt", "ubuntu", "25.04"),
    ("openlitespeed", "dnf", "rocky", "9.6"),
    ("caddy", "apt", "debian", "12"),
)


class Batch1PlanTests(ComponentServer):

    def check_plan(self, component, manager, os_id, version):
        self.os(os_id, version)
        return self.plan(component, manager)

    def test_promoted_releases_select_supported(self):
        for component, manager, os_id, version, variant in SUPPORTED:
            with self.subTest(component=component, os=os_id, version=version):
                entry = self.check_plan(component, manager, os_id, version)
                self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                                 (variant, "supported", "INSTALL", "INSTALL"), entry["reasons"])
                self.assertNotIn("draft", " ".join(entry["reasons"]))

    def test_held_release_keeps_its_draft_fallback(self):
        for component, manager, os_id, version, variant in DRAFT:
            with self.subTest(component=component, os=os_id, version=version):
                entry = self.check_plan(component, manager, os_id, version)
                self.assertEqual((entry["variant_id"], entry["support"], entry["decision"], entry["action"]),
                                 (variant, "draft", "INSTALL", "REVIEW"), entry["reasons"])

    def test_unlisted_releases_stay_blocked(self):
        for component, manager, os_id, version in BLOCKED:
            with self.subTest(component=component, os=os_id, version=version):
                entry = self.check_plan(component, manager, os_id, version)
                self.assertEqual(entry["decision"], "BLOCKED")
                self.assertIsNone(entry["variant_id"])

    def test_rocky_variant_matches_the_el10_fallback_apart_from_scope(self):
        variants = {v["variant_id"]: v for v in load("openlitespeed")["variants"]}
        ids = list(variants)
        self.assertLess(ids.index("rocky102-vendor"), ids.index("el10-vendor"))
        rocky, el10 = dict(variants["rocky102-vendor"]), dict(variants["el10-vendor"])
        self.assertEqual(rocky.pop("platform")["os"], [{"id": "rocky", "versions": ["10.2"]}])
        self.assertEqual(el10.pop("platform")["os"],
                         [{"id": "almalinux", "versions": ["10"]}, {"id": "rocky", "versions": ["10"]}])
        rocky.pop("variant_id"), el10.pop("variant_id")
        self.assertEqual(rocky.pop("support"), "supported")
        self.assertEqual(el10.pop("support"), "supported")
        self.assertEqual(rocky, el10)

    def test_mysql_ubuntu26_differs_only_in_scope(self):
        variants = {v["variant_id"]: v for v in load("mysql")["variants"]}
        main, u26 = dict(variants["apt-ubuntu"]), dict(variants["apt-ubuntu26"])
        self.assertEqual(main.pop("platform")["os"], [{"id": "ubuntu", "versions": ["22.04", "24.04"]}])
        self.assertEqual(u26.pop("platform")["os"], [{"id": "ubuntu", "versions": ["26.04"]}])
        self.assertEqual((main.pop("support"), u26.pop("support")), ("supported", "supported"))
        main.pop("variant_id"), u26.pop("variant_id")
        self.assertEqual(main, u26)


class Batch1DraftApplyTests(ComponentServer):

    def apply(self, component, manager, variant):
        definition = json.dumps(load(component))
        return self.bash(f"""
begin_transaction {PLAN_A} {manager} '[]' || exit 90
apply_component {PLAN_A} {manager} {shlex.quote(definition)} {variant}""")

    def refused(self, component, manager, os_id, version, variant):
        self.os(os_id, version)
        self.configure(manager)
        before = self.read("packages.json")
        result = self.apply(component, manager, variant)
        self.assertNotIn(result.returncode, (0, 90), result.stderr)
        self.assertIn(f"Variant {variant} is a draft; installation is not allowed.", result.stderr)
        self.assertEqual(self.read("packages.json"), before)

    def test_mongodb_debian12_draft_refused(self):
        self.refused("mongodb", "apt", "debian", "12", "debian12-vendor")

    def passes_gate(self, component, manager, os_id, version, variant):
        self.os(os_id, version)
        self.configure(manager)
        result = self.apply(component, manager, variant)
        self.assertNotEqual(result.returncode, 90, result.stderr)
        self.assertNotIn("is a draft", result.stderr)

    def test_openlitespeed_rocky102_passes_draft_gate(self):
        self.passes_gate("openlitespeed", "dnf", "rocky", "10.2", "rocky102-vendor")

    def test_mysql_ubuntu22_passes_draft_gate(self):
        self.passes_gate("mysql", "apt", "ubuntu", "22.04", "apt-ubuntu")

    def test_former_drafts_pass_draft_gate(self):
        for args in (("openlitespeed", "dnf", "rocky", "10.3", "el10-vendor"),
                     ("mysql", "apt", "ubuntu", "26.04", "apt-ubuntu26"),
                     ("caddy", "apt", "ubuntu", "26.04", "ubuntu26-vendor")):
            with self.subTest(args=args):
                self.setUp()  # a fresh server (and transaction) for each
                self.passes_gate(*args)
