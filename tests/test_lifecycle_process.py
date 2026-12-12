"""Actual process-exit gates. HM_LIFECYCLE_PROBE_EXE selects a one-file probe."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.request import urlopen

import psutil
import zmq
import socketio


class LifecycleProcessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.processes = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

    def launch(self, mode='clean', web_port=0, ctrl_port=0):
        ready = self.root / 'ready.json'
        ready.unlink(missing_ok=True)
        exe = os.environ.get('HM_LIFECYCLE_PROBE_EXE')
        command = [exe] if exe else [sys.executable, '-m', 'tests.lifecycle_probe']
        process = subprocess.Popen(
            command + [mode, str(self.root), str(web_port), str(ctrl_port)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.processes.append(process)
        if mode == 'startup-failure':
            return process, None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if ready.exists():
                try:
                    return process, json.loads(ready.read_text())
                except json.JSONDecodeError:
                    pass
            if process.poll() is not None:
                self.fail(f'Probe failed during startup: {process.communicate()}')
            time.sleep(.025)
        self.fail('Probe startup timed out')

    def shutdown(self, endpoints):
        context = zmq.Context()
        client = context.socket(zmq.REQ)
        client.setsockopt(zmq.LINGER, 0)
        client.setsockopt(zmq.RCVTIMEO, 3000)
        client.setsockopt(zmq.SNDTIMEO, 3000)
        try:
            client.connect(endpoints['ctrl'])
            client.send_json({'cmd': 'ping'})
            self.assertTrue(client.recv_json()['ok'])
            started = time.monotonic()
            client.send_json({'cmd': 'shutdown', 'shutdown_token': 'acceptance'})
            self.assertEqual(client.recv_json(), {'ok': True, 'result': {'stopping': True}})
            # This assertion is made at the receiver, before receipt confirmation.
            self.assertTrue((self.root / 'profile' / 'bus.json').exists())
            client.send_json({'cmd': 'shutdown_received', 'args': {'token': 'acceptance'}})
            self.assertTrue(client.recv_json()['ok'])
            return started
        finally:
            client.close()
            context.term()

    def test_clean_exit_real_socketio_and_same_port_restart(self):
        process, endpoints = self.launch()
        with urlopen(f"http://127.0.0.1:{endpoints['web']}/socket.io/?EIO=4&transport=polling",
                     timeout=3) as response:
            handshake = response.read().decode()
        self.assertTrue(handshake.startswith('0{'), handshake)
        disconnected = threading.Event()
        client = socketio.Client(reconnection=False)
        client.on('disconnect', lambda *args: disconnected.set())
        client.connect(f"http://127.0.0.1:{endpoints['web']}", transports=['websocket'])
        self.addCleanup(client.disconnect)
        started = self.shutdown(endpoints)
        output = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, output)
        self.assertLess(time.monotonic() - started, 10)
        self.assertFalse((self.root / 'profile' / 'bus.json').exists())
        self.assertTrue(disconnected.wait(2))
        self.assertEqual((self.root / 'executions.txt').read_text(), '1')

        ctrl_port = int(endpoints['ctrl'].rsplit(':', 1)[1])
        restarted, current = self.launch(web_port=endpoints['web'], ctrl_port=ctrl_port)
        self.shutdown(current)
        output = restarted.communicate(timeout=10)
        self.assertEqual(restarted.returncode, 0, output)
        self.assertEqual((self.root / 'executions.txt').read_text(), '1')

    def test_blocked_job_forces_nonzero_process_exit(self):
        process, endpoints = self.launch('blocked-job')
        started = self.shutdown(endpoints)
        output = process.communicate(timeout=11)
        self.assertEqual(process.returncode, 2, output)
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn('jobs blocked', output[1])
        self.assertFalse((self.root / 'profile' / 'bus.json').exists())

    def test_held_driver_lock_reaps_owned_worker_and_exits(self):
        process, endpoints = self.launch('driver-lock')
        started = self.shutdown(endpoints)
        output = process.communicate(timeout=11)
        self.assertEqual(process.returncode, 2, output)
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn('driver blocked', output[1])
        self.assertFalse(psutil.pid_exists(endpoints['child']))

    def test_startup_failure_returns_nonzero_and_removes_endpoint(self):
        process, _ = self.launch('startup-failure')
        output = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 1, output)
        self.assertIn('injected web bind failure', output[1])
        self.assertFalse((self.root / 'profile' / 'bus.json').exists())


if __name__ == '__main__':
    unittest.main()
