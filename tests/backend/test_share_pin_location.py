import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from bridge.webui.app import App


class PinLocationTests(unittest.TestCase):
    def test_custom_file_and_nondefault_port_used_for_authorization_and_listing(self):
        with tempfile.TemporaryDirectory() as folder:
            app = object.__new__(App)
            app.config = SimpleNamespace(known_hosts=Path(folder)/'custom-pins',
                                        inventory=Path(folder)/'inventory.json', definitions_dir=None)
            app.temporary = {}
            app.targets = lambda: [{'target_id': 'saved', 'host': 'example.test', 'port': 2222}]
            with mock.patch('bridge.webui.app.known_host_fingerprints', return_value={'SHA256:pin'}) as auth, \
                 mock.patch('bridge.webui.app.known_hosts_fingerprints', return_value={'SHA256:pin'}) as listing:
                self.assertEqual(app.pinned_keys('saved'), app.listed_keys('saved'))
                auth.assert_called_once_with('[example.test]:2222', known_hosts=str(app.config.known_hosts))
                listing.assert_called_once_with(str(app.config.known_hosts), '[example.test]:2222')

    def test_saved_run_environment_keeps_configured_pin_file(self):
        app = object.__new__(App)
        app.config = SimpleNamespace(known_hosts=Path('/private/custom-pins'),
                                    inventory=Path('/private/inventory.json'), definitions_dir=None)
        app.temporary = {}
        self.assertEqual(app.env('saved')['DSSA_KNOWN_HOSTS'], '/private/custom-pins')
