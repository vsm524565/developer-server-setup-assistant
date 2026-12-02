"""The production bridge serves Unix JSON without opening a Python HTTP port."""
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from bridge.webui.auth import Users
from tests.backend.test_webui_api import UnixConnection


class ApiOnlyTests(unittest.TestCase):
    def test_unix_api_starts_even_when_legacy_http_port_is_occupied(self):
        with tempfile.TemporaryDirectory() as folder, socket.socket() as occupied:
            base = Path(folder)
            Users(base/'users.json').add('alice', 'fixture password only')
            occupied.bind(('127.0.0.1', 0)); occupied.listen()
            path = str(base/'api.sock')
            env = dict(os.environ, DSSA_WEBUI_HOME=folder, XDG_STATE_HOME=str(base/'state'))
            process = subprocess.Popen([sys.executable, '-m', 'bridge.webui', 'serve', '--api-only',
                                        '--api-socket', path, '--port', str(occupied.getsockname()[1])],
                                       env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
            try:
                deadline = time.monotonic()+8
                while not Path(path).exists() and process.poll() is None and time.monotonic()<deadline:
                    time.sleep(.05)
                self.assertIsNone(process.poll())
                conn = UnixConnection(path)
                conn.request('POST','/api/login',json.dumps({'user':'alice','password':'fixture password only'}),
                             {'Content-Type':'application/json'})
                response=conn.getresponse();data=json.loads(response.read());conn.close()
                self.assertEqual(response.status,200)
                self.assertIn('token',data)
            finally:
                if process.poll() is None:process.send_signal(signal.SIGINT)
                try: out, err = process.communicate(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill();out,err=process.communicate()
                self.assertEqual(process.returncode,0,err)
                self.assertIn('Unix API only',out)

    def test_api_only_requires_a_socket(self):
        result=subprocess.run([sys.executable,'-m','bridge.webui','serve','--api-only'],
                              capture_output=True,text=True)
        self.assertEqual(result.returncode,2)
        self.assertIn('--api-only requires --api-socket',result.stderr)
