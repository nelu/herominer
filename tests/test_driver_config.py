import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from seleniumwire import SeleniumWireOptions
from seleniumwire import backend as wire_backend
from seleniumwire_gpl import UndetectedChrome
from undetected_chromedriver import ChromeOptions

with patch.dict(os.environ, {'HM_DISABLE_REDIS_LOGGING': '1'}):
    from hm.driver.browser import BrowserSession, ManagedUndetectedChrome
    from hm.driver.chromedriver import detect_browser_major, resolve_browser_version, resolve_driver_settings


class DriverConfigurationTestCase(unittest.TestCase):
    def test_builds_lw_undetected_driver(self):
        conf = {
            'driver_version': 135,
            'headless': True,
            'binary_location': r'C:\Browser\brave.exe',
            'user_data_dir': r'C:\Browser\profile',
            'driver_executable_path': None,
            'driver_cache_dir': r'C:\HeroMiner\drivers',
            'seleniumwire_options': {
                'auto_config': True,
                'disable_capture': False,
                'exclude_hosts': [],
                'request_storage': 'memory',
                'request_storage_max_size': 100,
                'storage_base_dir': r'C:\HeroMiner\data',
                'verify_ssl': False,
            },
        }
        driver = MagicMock()

        with patch('hm.driver.chromedriver.detect_browser_major', return_value=None), \
             patch('undetected_chromedriver.Patcher') as patcher, \
             patch('hm.driver.browser.ManagedUndetectedChrome', return_value=driver) as driver_class:
            patcher.data_path = ''
            result = BrowserSession.get_selenium(conf)

        self.assertIs(result, driver)
        driver.maximize_window.assert_called_once_with()

        kwargs = driver_class.call_args.kwargs
        self.assertEqual(kwargs['version_main'], 135)
        self.assertTrue(kwargs['headless'])
        self.assertEqual(kwargs['user_data_dir'], conf['user_data_dir'])
        self.assertIsInstance(kwargs['options'], ChromeOptions)
        self.assertEqual(kwargs['options'].binary_location, conf['binary_location'])
        self.assertNotIn('driver_executable_path', kwargs)

        wire_options = kwargs['seleniumwire_options']
        self.assertIsInstance(wire_options, SeleniumWireOptions)
        self.assertTrue(wire_options.auto_config)
        self.assertFalse(wire_options.disable_capture)
        self.assertEqual(wire_options.exclude_hosts, [])
        self.assertEqual(wire_options.request_storage, 'memory')
        self.assertEqual(wire_options.request_storage_max_size, 100)
        self.assertFalse(wire_options.verify_ssl)

    def test_autodetects_browser_major_when_version_unset(self):
        conf = {
            'driver_version': None,
            'headless': False,
            'binary_location': r'C:\Browser\brave.exe',
            'user_data_dir': r'C:\Browser\profile',
            'driver_executable_path': None,
            'driver_cache_dir': r'C:\HeroMiner\drivers',
            'seleniumwire_options': {},
        }
        driver = MagicMock()
        with patch('hm.driver.chromedriver.detect_browser_major', return_value=135), \
             patch('undetected_chromedriver.Patcher') as patcher, \
             patch('hm.driver.browser.ManagedUndetectedChrome', return_value=driver) as driver_class:
            patcher.data_path = ''
            BrowserSession.get_selenium(conf)

        self.assertEqual(driver_class.call_args.kwargs['version_main'], 135)
        self.assertEqual(patcher.data_path, conf['driver_cache_dir'])

    def test_explicit_driver_path_skips_download_path(self):
        with TemporaryDirectory() as td:
            driver_path = Path(td) / 'chromedriver.exe'
            driver_path.write_text('x', encoding='utf-8')
            conf = {
                'driver_version': None,
                'headless': False,
                'binary_location': r'C:\Browser\brave.exe',
                'user_data_dir': r'C:\Browser\profile',
                'driver_executable_path': str(driver_path),
                'driver_cache_dir': td,
                'seleniumwire_options': {},
            }
            driver = MagicMock()
            with patch('hm.driver.chromedriver.detect_browser_major', return_value=135) as detect, \
                 patch('undetected_chromedriver.Patcher') as patcher, \
                 patch('hm.driver.browser.ManagedUndetectedChrome', return_value=driver) as driver_class:
                patcher.data_path = ''
                BrowserSession.get_selenium(conf)

        self.assertEqual(driver_class.call_args.kwargs['driver_executable_path'], str(driver_path))
        detect.assert_called_once()

    def test_resolve_browser_version_values(self):
        self.assertIsNone(resolve_browser_version(None))
        self.assertIsNone(resolve_browser_version(''))
        self.assertIsNone(resolve_browser_version('0'))
        self.assertIsNone(resolve_browser_version('auto'))
        self.assertIsNone(resolve_browser_version(0))
        self.assertEqual(resolve_browser_version('135'), 135)
        self.assertEqual(resolve_browser_version(135), 135)

    def test_detect_browser_major_reads_windows_file_version(self):
        fake_api = MagicMock()
        fake_api.GetFileVersionInfo.return_value = {'FileVersionMS': (135 << 16) | 0}
        fake_api.HIWORD.side_effect = lambda v: (v >> 16) & 0xFFFF
        with patch('pathlib.Path.is_file', return_value=True), \
             patch.dict('sys.modules', {'win32api': fake_api}):
            self.assertEqual(detect_browser_major(r'C:\Browser\brave.exe'), 135)

    def test_resolve_driver_settings_errors_when_version_unknown(self):
        with patch('hm.driver.chromedriver.detect_browser_major', return_value=None):
            with self.assertRaises(RuntimeError):
                resolve_driver_settings({
                    'driver_version': None,
                    'binary_location': r'C:\Browser\missing.exe',
                    'driver_executable_path': None,
                    'driver_cache_dir': None,
                })

    def test_quit_stops_proxy_backend_once(self):
        driver = ManagedUndetectedChrome.__new__(ManagedUndetectedChrome)
        driver.backend = MagicMock()
        driver.backend.event_loop = None
        driver.backend.thread = None

        with patch.object(UndetectedChrome, 'quit', autospec=True) as uc_quit:
            driver.quit()
            driver.quit()

        driver_quit_calls = [call for call in uc_quit.call_args_list if call.args[0] is driver]
        self.assertEqual(len(driver_quit_calls), 2)
        driver.backend._shutdown_mitmproxy.assert_called_once_with()
        driver.backend.storage.cleanup.assert_called_once_with()

    def test_quit_closes_real_proxy_event_loop(self):
        with TemporaryDirectory() as temp_dir:
            backend = wire_backend.create(SeleniumWireOptions(
                request_storage='memory',
                storage_base_dir=temp_dir,
            ))
            ca_path = Path(backend.storage.home_dir) / 'mitmproxy-ca.pem'
            self.assertTrue(ca_path.is_file())

            driver = ManagedUndetectedChrome.__new__(ManagedUndetectedChrome)
            driver.backend = backend
            with patch.object(UndetectedChrome, 'quit'):
                driver.quit()

            self.assertFalse(backend.thread.is_alive())
            self.assertTrue(backend.event_loop.is_closed())


if __name__ == '__main__':
    unittest.main()
