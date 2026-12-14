"""Task-runner acceptance gate. HM_TASKS_PROBE_EXE selects a compiled probe."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class TasksProcessTests(unittest.TestCase):
    def test_task_catalog_survives_restart_and_websocket_removal(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        exe = os.environ.get('HM_TASKS_PROBE_EXE')
        command = [exe] if exe else [sys.executable, '-m', 'tests.tasks_probe']
        process = subprocess.Popen(
            command + [root],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=180)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
            self.fail(f'Probe timed out\nstdout:\n{stdout}\nstderr:\n{stderr}')
        self.assertEqual(process.returncode, 0, f'stdout:\n{stdout}\nstderr:\n{stderr}')
        self.assertIn('TASKS PROBE OK', stdout)
        self.assertTrue((Path(root) / 'events.txt').exists())


if __name__ == '__main__':
    unittest.main()
