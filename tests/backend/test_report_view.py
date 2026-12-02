"""Native report JSON must never return arbitrary saved fields or another owner's link."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from bridge.webui import report_view

PID='11111111-2222-4333-8444-555555555555'
LINK='https://secret.vivekshyamm.com/#v1.'+'A'*43+'.'+'B'*43

class ReportViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.folder=self.root/PID;self.folder.mkdir()
        self.plan={'plan_id':PID,'target':{'target_id':'old','host_key_sha256':'SHA256:known'},'operation':'install','package_manager':'apt','created_at':'2026-12-01T12:00:00Z','runnable':['aapanel'],'steps':[{'component':'aapanel','action':'INSTALL','variant_id':'x','reasons':[]}]}
        self.record={'state':'ready','link':LINK,'expires_at':2000000000000,'revoke_token':'NeverExposeRevoke','password':'NeverExposePassword'}
        self.app=SimpleNamespace(config=SimpleNamespace(testing=False),temporary={},plan_owners={PID:{'owner':'alice','connection':'ended'}},connection_host=lambda _: '192.0.2.1',shares=SimpleNamespace(for_owner=lambda _,user:self.record if user=='alice' else None),share_connections=lambda *_:[{'id':'saved:web','label':'web','private':'NeverExposeConnection'}])
        self.state={'historical':True,'plan_id':PID}
        for target,value in [('bridge.webui.report_view.plan_view.plan_state',(self.state,self.plan)),('bridge.webui.report_view.run.runs_dir',self.root)]:
            p=mock.patch(target,return_value=value);p.start();self.addCleanup(p.stop)
        self.write()
    def write(self,**extra):
        data={'status':'completed','finished_at':'2026-12-01T12:10:00Z','password':'NeverExposeSummary','results':[{'component':'aapanel','outcome':'installed','password':'NeverExposeEntry','access':{'scheme':'https','port':12345,'path':'/aapanel','username':'aapanel','password':'NeverExposeAccess'}},{'component':'not-selected','outcome':'NeverExposeUnknown'}]}
        data.update(extra);(self.folder/'summary.json').write_text(json.dumps(data))
    def test_owner_gets_only_allowlisted_report_and_link(self):
        view=report_view.get_view(self.app,'alice',PID);s=json.dumps(view)
        self.assertIn(LINK,s);self.assertNotIn('NeverExpose',s)
        self.assertEqual(view['report']['rows'],[{'component':'aapanel','outcome':'installed'}])
        self.assertEqual(view['report']['panels'][0]['share']['connections'],[{'id':'saved:web','label':'web'}])
        self.assertTrue(view['historical']);self.assertFalse(view['legacy'])
    def test_other_authorized_reader_gets_no_share_or_recovery(self):
        view=report_view.get_view(self.app,'bob',PID)
        self.assertIsNone(view['report']['panels'][0]['share']);self.assertNotIn(LINK,json.dumps(view))
    def test_plan_authorization_happens_before_private_access(self):
        self.app.shares.for_owner=mock.Mock(side_effect=AssertionError('must not read'))
        with mock.patch.object(report_view.plan_view,'plan_state',side_effect=KeyError('No such plan')):
            with self.assertRaises(KeyError):report_view.get_view(self.app,'bob',PID)
        self.app.shares.for_owner.assert_not_called()
    def test_malformed_unknown_and_unselected_fields_are_not_echoed(self):
        self.write(status=['NeverExposeStatus'],finished_at='NeverExposeTime',results=[{'component':'aapanel','outcome':{'x':'NeverExposeOutcome'}},{'component':'aapanel','outcome':'installed','access':{'scheme':'https','port':True,'path':'/aapanel','username':'aapanel'}}])
        view=report_view.get_view(self.app,'alice',PID)
        self.assertNotIn('NeverExpose',json.dumps(view));self.assertEqual(view['report']['panels'],[])
    def test_missing_unreadable_oversized_and_linked_reports(self):
        f=self.folder/'summary.json';f.unlink()
        self.assertEqual(report_view.get_view(self.app,'alice',PID)['report']['state'],'missing')
        f.write_text('not json');self.assertEqual(report_view.get_view(self.app,'alice',PID)['report']['state'],'unreadable')
        f.write_text('x'*(1048576+1));self.assertEqual(report_view.get_view(self.app,'alice',PID)['report']['state'],'unreadable')
        target=self.root/'private';f.rename(target);f.symlink_to(target)
        self.assertEqual(report_view.get_view(self.app,'alice',PID)['report']['state'],'missing')
    def test_invalid_share_never_returns_a_link(self):
        self.record.update(link='javascript:NeverExpose',expires_at=1)
        share=report_view.get_view(self.app,'alice',PID)['report']['panels'][0]['share']
        self.assertEqual(share['state'],'failed');self.assertNotIn('link',share)

    def test_completed_state_cannot_echo_raw_already_run_fields(self):
        self.state.update(historical=False, already_run={'status':'NeverExposeStatus','outcomes':'NeverExposeOutcome'})
        (self.folder/'summary.json').write_text('invalid')
        view=report_view.get_view(self.app,'alice',PID)
        self.assertEqual(view['already_run'],{'status':'unrecognised','outcomes':''})
        self.assertNotIn('NeverExpose',json.dumps(view))
