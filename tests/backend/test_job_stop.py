"""Owner cancellation releases a waiting local job without claiming remote rollback."""
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from bridge.components.approval import ApprovalError
from bridge.webui.api import ApiHandler
from bridge.webui.jobs import Job


class StopTests(unittest.TestCase):
    def test_waiting_process_finishes_and_other_job_is_untouched(self):
        events = [threading.Event(), threading.Event()]
        with mock.patch('bridge.webui.jobs.run._finish',
                        side_effect=lambda rc, *args: SimpleNamespace(exit_code=rc, summary=None)):
            jobs = [Job('apply', [sys.executable, '-c', 'import sys;sys.stdin.readline()'],
                        dict(os.environ), '11111111-1111-4111-8111-111111111111',
                        'test', 'alice', lambda job, event=e: event.set()).start() for e in events]
            try:
                jobs[0].stop()
                self.assertTrue(events[0].wait(8))
                self.assertIsNotNone(jobs[0].finished)
                self.assertNotEqual(jobs[0].code, 0)
                self.assertIsNone(jobs[1].finished)
                with self.assertRaises(ValueError):
                    jobs[0].send('not sent')
            finally:
                if jobs[1].finished is None:
                    jobs[1].stop()
                self.assertTrue(events[1].wait(8))

    def test_descendant_retaining_stdout_is_stopped_after_leader_exits(self):
        done = threading.Event()
        child = "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);print('child-ready',flush=True);time.sleep(60)"
        script = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(child) + "]);time.sleep(60)"
        with mock.patch('bridge.webui.jobs.run._finish',
                        side_effect=lambda rc, *args: SimpleNamespace(exit_code=rc, summary=None)):
            job = Job('apply', [sys.executable, '-c', script], dict(os.environ),
                      '11111111-1111-4111-8111-111111111111', 'test', 'alice', lambda _: done.set()).start()
            try:
                deadline = time.monotonic() + 5
                while b'child-ready' not in job.output and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertIn(b'child-ready', job.output)
                job.stop()
                self.assertTrue(done.wait(8), 'a descendant must not leave the job busy')
                self.assertIsNotNone(job.finished)
            finally:
                if job.finished is None:
                    os.killpg(job._process.pid, __import__('signal').SIGKILL)
                    done.wait(5)

    def test_only_starter_can_stop_a_shared_job(self):
        job = SimpleNamespace(id='0011223344556677', user='alice', target='saved', plan_id='p', stop=mock.Mock())
        handler = object.__new__(ApiHandler)
        handler.app = SimpleNamespace(jobs=SimpleNamespace(get=lambda _: job),
                                      may_see_job=lambda user, job: True, audit=mock.Mock())
        with self.assertRaises(ApprovalError):
            handler.job_call('POST', 'bob', job.id, 'stop', {})
        job.stop.assert_not_called()
        self.assertEqual(handler.job_call('POST', 'alice', job.id, 'stop', {}), {'stop_requested': True})
        job.stop.assert_called_once()
