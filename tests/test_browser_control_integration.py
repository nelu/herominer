"""Opt-in live test for the Chromium driver dashboard controls.

Run with::

    $env:HM_RUN_INTEGRATION_TESTS=1
    python -m unittest -v tests.test_browser_control_integration

The test uses a persistent, repository-local environment under
``data/integration/browser-control``. The copied Brave installation and driver
cache are refreshed as needed, but the browser profiles are never deleted, so
credentials established there are reused by later runs. Login itself is
outside the scope of this suite. Set ``HM_GAME_URL`` to a lightweight page if
the configured game URL is not reachable in the test environment.
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path

from hm.config.opts import driver_conf, load_config
from tests import browser_control_probe as probe

PROBE = Path(__file__).with_name('browser_control_probe.py')


@unittest.skipUnless(
    os.environ.get('HM_RUN_INTEGRATION_TESTS') == '1',
    'Set HM_RUN_INTEGRATION_TESTS=1 to run live browser control tests.',
)
class BrowserControlIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        load_config({})
        source_value = (
            os.environ.get('HM_BROWSER_SOURCE')
            or driver_conf()['binary_location']
        )
        if not source_value:
            raise unittest.SkipTest('No configured Brave binary')
        source = Path(source_value)
        if not source.is_file():
            raise unittest.SkipTest(f'Brave binary not found: {source}')

        cls.repo = Path(__file__).resolve().parents[1]
        cls.root = probe.integration_root()
        cls.root.mkdir(parents=True, exist_ok=True)
        cls.lock = probe.acquire_lock(cls.root)
        try:
            probe.terminate_root_processes(cls.root)
            cls.binary = probe.prepare_environment(cls.root, source)
        except BaseException:
            probe.release_lock(cls.lock)
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            probe.terminate_root_processes(cls.root)
        finally:
            probe.release_lock(cls.lock)

    def tearDown(self):
        probe.terminate_root_processes(self.root)

    def environment(self, mode):
        env = os.environ.copy()
        src = str(self.repo / 'src')
        pythonpath = env.get('PYTHONPATH')
        env['PYTHONPATH'] = os.pathsep.join([src, pythonpath]) if pythonpath else src
        env.update({
            'HM_BROWSER_BINARY': str(self.binary),
            'HM_SELENIUM_DATA': str(
                self.root / ('profile' if mode == 'managed' else 'profile-unmanaged')
            ),
            'HM_DRIVER_DIR': str(self.root / 'drivers'),
            'HM_DATA_DIR': str(self.root / 'data'),
            'HM_PROFILE_DIR': str(self.root / 'state'),
            'HM_INPUT_HTTP_DIR': str(self.root / 'input-http'),
            'HM_BROWSER_INTEGRATION_ROOT': str(self.root),
            'HM_INTEGRATION_ROOT': str(self.root),
            'HM_DISABLE_REDIS_LOGGING': '1',
        })
        return env

    def run_probe(self, mode):
        result = subprocess.run(
            [sys.executable, '-B', str(PROBE), mode],
            cwd=self.repo,
            env=self.environment(mode),
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(
            result.returncode,
            0,
            f'browser control probe failed ({mode})\n'
            f'stdout:\n{result.stdout}\nstderr:\n{result.stderr}',
        )

    def test_managed_browser_start_and_kill(self):
        self.run_probe('managed')

    def test_unmanaged_browser_is_detected_but_not_killed(self):
        self.run_probe('unmanaged')


if __name__ == '__main__':
    unittest.main()
