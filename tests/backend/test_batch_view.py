"""The Batch API model enforces ownership before reading any plan."""
import unittest
from types import SimpleNamespace
from unittest import mock

from bridge.components.approval import ApprovalError, CONFIRMATION
from bridge.webui import batch_view

BID = '0123456789abcdef'
PID = '11111111-2222-4333-8444-555555555555'


class BatchViewTests(unittest.TestCase):
    def setUp(self):
        self.app = SimpleNamespace(
            config=SimpleNamespace(testing=False),
            batches={BID: {'user': 'alice', 'state': 'planned', 'plans': [PID], 'jobs': []}},
            targets=mock.Mock(return_value=[{'target_id': 'web1', 'host': 'example.invalid'}]),
            lab=mock.Mock(return_value=False), may_see=mock.Mock(return_value=True),
            catalog=mock.Mock(return_value=[{'id': 'nginx', 'name': 'Nginx'}]),
            release_refuses=mock.Mock(return_value=False), approve_batch=mock.Mock(),
            apply_batch=mock.Mock(), make_plans=mock.Mock(return_value=[PID]),
            new_batch=mock.Mock(return_value=BID))
        self.plan = {'plan_id': PID, 'target': {'target_id': 'web1', 'host_key_sha256': 'SHA256:test'},
                     'package_manager': 'apt', 'operation': 'install', 'created_at': 'now',
                     'steps': [{'component': 'nginx', 'action': 'INSTALL', 'variant_id': 'apt',
                                'reasons': ['Not installed.']}], 'runnable': ['nginx']}

    def test_form_only_offers_authorized_servers_and_catalog(self):
        self.app.may_see.return_value = False
        view = batch_view.get_form(self.app, 'alice')
        self.assertEqual(view['servers'], [])
        self.assertEqual(view['components'], [{'id': 'nginx', 'name': 'Nginx'}])
        self.assertFalse(view['testing'])

    def test_other_user_cannot_read_or_change_batch(self):
        with mock.patch.object(batch_view.run, 'load_plan') as load:
            for call in (lambda: batch_view.get_view(self.app, 'bob', BID),
                         lambda: batch_view.approve(self.app, 'bob', BID, {}, True),
                         lambda: batch_view.apply(self.app, 'bob', BID)):
                with self.assertRaises(KeyError):
                    call()
            load.assert_not_called()
        self.app.approve_batch.assert_not_called()
        self.app.apply_batch.assert_not_called()

    def test_inaccessible_temporary_plan_is_not_exposed(self):
        self.app.may_see.return_value = False
        with mock.patch.object(batch_view.run, 'load_plan', return_value=(b'{}', self.plan, None)):
            with self.assertRaises(KeyError):
                batch_view.get_view(self.app, 'alice', BID)

    def test_release_refusal_hides_draft_variant_and_blocks_actions(self):
        self.plan['steps'][0]['support'] = 'draft'
        self.app.release_refuses.return_value = True
        with mock.patch.object(batch_view.run, 'load_plan', return_value=(b'{}', self.plan, None)):
            view = batch_view.get_view(self.app, 'alice', BID)
            self.assertEqual(view['plans'][0]['steps'][0]['action'], 'BLOCKED')
            self.assertIsNone(view['plans'][0]['steps'][0]['variant'])
            for call in (lambda: batch_view.approve(self.app, 'alice', BID, {}, True),
                         lambda: batch_view.apply(self.app, 'alice', BID)):
                with self.assertRaises(ApprovalError):
                    call()
        self.app.approve_batch.assert_not_called()
        self.app.apply_batch.assert_not_called()

    def test_approve_passes_typed_names_and_review_confirmation(self):
        with mock.patch.object(batch_view.run, 'load_plan', return_value=(b'{}', self.plan, None)):
            view = batch_view.get_view(self.app, 'alice', BID)
            self.assertTrue(view['plans'][0]['plan_hash'].startswith('sha256:'))
            batch_view.approve(self.app, 'alice', BID, {'panel': 'panel'}, True)
        self.app.approve_batch.assert_called_once_with(
            'alice', BID, {'panel': 'panel', '_confirm': CONFIRMATION})

    def test_apply_preserves_sequential_app_runner(self):
        self.app.batches[BID]['state'] = 'approved'
        with mock.patch.object(batch_view.run, 'load_plan', return_value=(b'{}', self.plan, None)):
            batch_view.apply(self.app, 'alice', BID)
        self.app.apply_batch.assert_called_once_with('alice', BID)

    def test_creation_routes_single_plan_or_batch(self):
        body = {'targets': ['web1'], 'components': ['nginx'], 'operation': 'install'}
        self.assertEqual(batch_view.create(self.app, 'alice', body), {'plan_id': PID})
        self.app.make_plans.return_value = [PID, PID]
        self.assertEqual(batch_view.create(self.app, 'alice', body), {'batch_id': BID})
        self.app.new_batch.assert_called_once_with('alice', [PID, PID])

    def test_creation_rejects_malformed_lists(self):
        with self.assertRaises(ValueError):
            batch_view.create(self.app, 'alice', {'targets': ['web1'], 'components': 'nginx'})
        self.app.make_plans.assert_not_called()
