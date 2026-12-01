"""OpenLiteSpeed service identity per platform (web UI beta follow-up 4).

The Ubuntu package's rc-inst.sh (openlitespeed 1.9.5-3+noble, inspected
2026-12-01) copies lshttpd.service into /etc/systemd/system, makes
lsws.service a symlink to it and enables lshttpd.service. systemd refuses
"enable" on that linked name, so Ubuntu variants manage lshttpd.service.
On Debian rc-inst.sh installs /etc/init.d/lsws instead (4.47 finding), and
EL keeps the lab-verified lsws.service.
"""
import json
import shlex

from tests.backend import test_components as components
from tests.backend.test_journal_rollback import MOCK, PLAN_A

UBUNTU = {"ubuntu22-vendor": "22.04", "ubuntu24-vendor": "24.04", "ubuntu26-vendor": "26.04"}
LSWS = ("debian13-vendor", "rocky102-vendor", "el10-vendor")
# All supported since the grouped promotion (2026-12-01).
SUPPORT = {"ubuntu22-vendor": "supported", "ubuntu24-vendor": "supported", "ubuntu26-vendor": "supported",
           "debian13-vendor": "supported", "rocky102-vendor": "supported", "el10-vendor": "supported"}
REFUSAL = "Failed to enable unit: Refusing to operate on alias name or linked unit file: lsws.service"


def variants(definition=None):
    return {v["variant_id"]: v for v in (definition or components.load("openlitespeed"))["variants"]}


def units(variant):
    return [(s["type"], s["unit"]) for s in variant["steps"] + variant["verification"] if "unit" in s]


class DefinitionTests(components.ComponentServer):
    def test_ubuntu_manages_the_real_unit_and_others_keep_lsws(self):
        found = variants()
        self.assertEqual({k: v["support"] for k, v in found.items()}, SUPPORT)
        for variant_id in UBUNTU:
            self.assertEqual(units(found[variant_id]),
                             [("service_enable", "lshttpd.service"), ("service_start", "lshttpd.service"),
                              ("service_active", "lshttpd.service")], variant_id)
        for variant_id in LSWS:
            self.assertEqual({u for _, u in units(found[variant_id])}, {"lsws.service"}, variant_id)

    def test_ubuntu_releases_select_their_supported_variants(self):
        for variant_id, version in UBUNTU.items():
            with self.subTest(version=version):
                self.os("ubuntu", version)
                entry = self.plan("openlitespeed", "apt")
                self.assertEqual((entry["variant_id"], entry["support"], entry["action"]),
                                 (variant_id, "supported", "INSTALL"))


class UbuntuServiceTests(components.ComponentServer):
    """A mocked Ubuntu systemd that behaves like the package's unit layout."""

    def setUp(self):
        super().setUp()
        self.configure("apt")
        pkg_units = self.read("pkg_units.json")
        pkg_units["openlitespeed"] = ["lshttpd.service", "lsws.service"]
        self.write("pkg_units.json", pkg_units)
        ports = self.read("unit_ports.json")
        ports["lshttpd.service"] = ports.pop("lsws.service")
        self.write("unit_ports.json", ports)
        # systemctl refuses enable on the linked lsws.service, as systemd does.
        real = self.tools / "real" / "systemctl"
        real.parent.mkdir()
        real.symlink_to(MOCK)
        wrapper = self.tools / "systemctl"
        wrapper.unlink()
        wrapper.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ " $* " == *" enable "* && " $* " == *" lsws.service "* ]]; then\n'
            f"  echo {shlex.quote(REFUSAL)} >&2; exit 1\n"
            "fi\n"
            f'exec {shlex.quote(str(real))} "$@"\n')
        wrapper.chmod(0o755)
        (self.state / "fingerprint").write_text("3E892522DB44E1B063D366C5011AA62DEDA1F085\n")

    def apply(self, definition, variant_id):
        result = self.bash(f"""
begin_transaction {PLAN_A} apt '[]' || exit 90
r="$(apply_component {PLAN_A} apt {shlex.quote(json.dumps(definition))} {variant_id} true)"; rc=$?
end_transaction {PLAN_A} "[$r]" || exit 91
printf '%s\\n' "$r"; exit $rc""")
        self.assertNotIn(result.returncode, (90, 91), result.stderr)
        return result, json.loads(result.stdout.strip().splitlines()[-1])

    def test_ubuntu_installs_and_verifies_through_lshttpd(self):
        for variant_id, version in UBUNTU.items():
            with self.subTest(version=version):
                self.os("ubuntu", version)
                result, outcome = self.apply(components.load("openlitespeed"), variant_id)
                self.assertEqual((result.returncode, outcome["outcome"]), (0, "installed"), result.stderr)
                self.assertNotIn("Refusing to operate", result.stderr)
                self.assertEqual(self.read("units.json")["lshttpd.service"],
                                 {"file_state": "enabled", "active": "active"})
                self.setUp()

    def test_previous_lsws_definition_reproduces_the_lab_failure(self):
        old = components.load("openlitespeed")
        for step in variants(old)["ubuntu24-vendor"]["steps"] + variants(old)["ubuntu24-vendor"]["verification"]:
            if "unit" in step:
                step["unit"] = "lsws.service"
        result, outcome = self.apply(old, "ubuntu24-vendor")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(outcome["outcome"], "failed_rolled_back", result.stderr)
        self.assertIn("Refusing to operate on alias name or linked unit file", result.stderr)


class DebianServiceTests(components.ComponentServer):
    def test_debian_sysv_lsws_still_installs(self):
        self.os("debian", "13")
        self.configure("apt")
        self.assertEqual(self.plan("openlitespeed", "apt")["variant_id"], "debian13-vendor")
        code, outcome, run = self.install("openlitespeed", "apt")
        self.assertEqual((code, outcome["outcome"]), (0, "installed"), run.stderr)
        self.assertEqual(self.read("units.json")["lsws.service"]["file_state"], "enabled")
