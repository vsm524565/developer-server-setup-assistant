"""Exact panel scopes accepted through Web UI Apply/report/reveal/login."""
from tests.backend.test_components import load
from tests.backend.test_panels import PanelServer

CASES = (
    ('aapanel', 'apt', 'debian', '13', 'debian13-vendor-installer'),
    ('aapanel', 'dnf', 'rocky', '10.2', 'rocky102-vendor-installer'),
    ('cyberpanel', 'dnf', 'almalinux', '10.3', 'almalinux103-vendor-installer'),
)


class ExactPromotions(PanelServer):
    def test_exact_scopes_select_supported_install_before_fallback(self):
        for component, manager, os_id, version, variant in CASES:
            with self.subTest(component=component, os=os_id):
                self.os(os_id, version)
                entry = self.plan_with(component, manager)
                self.assertEqual((entry['variant_id'], entry['support'], entry['action']),
                                 (variant, 'supported', 'INSTALL'), entry['reasons'])
                if component == 'aapanel':
                    self.assertIn('install_disclosure', next(v for v in load(component)['variants']
                                                            if v['variant_id'] == variant))

    def test_neighbouring_cyberpanel_scopes_stay_draft(self):
        for version in ('9.6', '10.2', '10.4', '10.30'):
            with self.subTest(version=version):
                self.os('almalinux', version)
                entry = self.plan_with('cyberpanel', 'dnf')
                self.assertEqual((entry['variant_id'], entry['support'], entry['action']),
                                 ('dnf-vendor-installer', 'draft', 'REVIEW'))

    def test_promoted_variants_keep_installer_and_verification_contracts(self):
        for component, manager, _, _, variant_id in CASES:
            variants = {v['variant_id']: v for v in load(component)['variants']}
            fallback = variants[f'{manager}-vendor-installer']
            promoted = variants[variant_id]
            for field in ('steps', 'hooks', 'verification', 'requirements', 'rollback'):
                self.assertEqual(promoted[field], fallback[field], (component, field))
