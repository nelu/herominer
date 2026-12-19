import os
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from multiprocessing import Event
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

import psutil
from selenium.common.exceptions import NoSuchWindowException

from hm import state
from hm.config.opts import CONF
from hm.driver.interface import DriverInterface
from hm.driver.control import DriverControl, ResourceSampler, find_process
from hm.driver.worker import open_game, page_details
from hm.utils import store
from hm.utils.bus import bus
from hm.web.websocket_server import SocketIOWebServer
from tests.config_helpers import config_overrides


class LiveDashboardTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(paths__profile_dir=str(root)))
        self.addCleanup(store.reset_connections)
        self.driver = DriverInterface()
        self.enterContext(patch('hm.driver.control.player', self.driver))
        self.find_process = self.enterContext(patch('hm.driver.control.find_process', return_value=('stopped', None)))
        self.enterContext(patch('hm.web.system_status.nvidia_gpus', return_value=None))
        self.enterContext(patch('hm.web.live_dashboard.cpu_percent', return_value=25.0))
        self.server = SocketIOWebServer()
        self.addCleanup(self.server.stop)
        self.client = self.connect()

    def connect(self):
        client = self.server.socketio.test_client(self.server.app)
        self.addCleanup(lambda: client.is_connected() and client.disconnect())
        client.emit('dashboard_subscribe')
        return client

    def wait_for(self, client, event, predicate) -> dict:
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            for packet in client.get_received():
                if packet['name'] == event and predicate(packet['args'][0]):
                    return packet['args'][0]
            time.sleep(.02)
        raise AssertionError(f'No matching {event} broadcast')

    def test_system_status_is_sent_on_subscribe_and_updated_for_viewers(self):
        initial = self.wait_for(self.client, 'system_status', lambda d: True)
        self.assertIsNone(initial['cpu'])
        self.assertEqual(set(initial), {'time', 'timezone', 'app_time', 'app_timezone', 'app_timezone_configured',
                                        'cpu', 'cpu_count', 'memory', 'memory_total', 'disk', 'gpu', 'uptime',
                                        'directory', 'data_directory', 'resources'})
        self.assertGreater(initial['resources']['memory'], 0)
        updated = self.wait_for(self.client, 'system_status', lambda d: d['cpu'] == 25.0)
        self.assertGreater(updated['time'], initial['time'])

        other = self.connect()
        self.assertEqual(self.wait_for(other, 'system_status', lambda d: True)['cpu'], 25.0)
        other.emit('dashboard_unsubscribe')
        self.wait_for(self.client, 'system_status', lambda d: d['time'] != updated['time'])
        self.assertNotIn('system_status', [packet['name'] for packet in other.get_received()])
        other.emit('dashboard_subscribe')
        self.assertEqual(self.wait_for(other, 'system_status', lambda d: True)['cpu'], 25.0)

    def test_idle_launch_duplicate_external_exit_and_unmanaged_kill(self):
        other = self.connect()
        release = threading.Event()
        proc = Mock(pid=os.getpid())
        proc.poll.return_value = None

        def launch(argv):
            self.assertEqual(argv, [CONF.driver.path])
            release.wait(2)
            return proc

        command = {'driver': 'macro-recorder', 'action': 'start'}
        with patch.object(self.driver, 'is_running', return_value=None), \
             patch('hm.driver.macrorecorder.subprocess.Popen', side_effect=launch) as popen:
            self.assertTrue(self.client.emit('driver_command', command, callback=True)['ok'])
            self.assertFalse(other.emit('driver_command', command, callback=True)['ok'])
            release.set()
            for client in (self.client, other):
                payload = self.wait_for(client, 'driver_status', lambda d: d['macro-recorder']['state'] == 'running')
                self.assertEqual(payload['macro-recorder']['pid'], proc.pid)
                self.assertEqual(payload['macro-recorder']['started'], psutil.Process(proc.pid).create_time())
                self.assertIs(payload['macro-recorder']['busy'], False)
            popen.assert_called_once()
        proc.poll.return_value = 0
        self.wait_for(other, 'driver_status', lambda d: d['macro-recorder']['state'] == 'stopped')
        self.find_process.return_value = 'unmanaged', psutil.Process(os.getpid())
        self.assertFalse(other.emit('driver_command', {**command, 'action': 'kill'}, callback=True)['ok'])
        payload = self.wait_for(other, 'driver_status', lambda d: d['macro-recorder']['state'] == 'unmanaged')
        for status in payload.values():
            self.assertEqual(status['pid'], os.getpid())
            self.assertEqual(status['started'], psutil.Process(os.getpid()).create_time())
            self.assertTrue({'busy', 'macro', 'tabs', 'url'}.isdisjoint(status))
        proc.terminate.assert_not_called()

    def test_browser_details_are_pushed_and_cleared_on_exit(self):
        proc = psutil.Process(os.getpid())
        with patch.object(self.driver, 'owned_browser', return_value=proc) as owned, \
             patch.object(self.driver, 'page_details', return_value={'tabs': 2, 'url': 'https://example.test/'}):
            payload = self.wait_for(self.client, 'driver_status', lambda d: d['chromium'].get('tabs') == 2)
            self.assertEqual(payload['chromium']['url'], 'https://example.test/')
            self.assertEqual(payload['chromium']['pid'], proc.pid)
            owned.return_value = None
            payload = self.wait_for(self.client, 'driver_status', lambda d: d['chromium']['state'] == 'stopped')
            self.assertTrue({'pid', 'started', 'tabs', 'url'}.isdisjoint(payload['chromium']))

    def test_committed_player_changes_and_reconnect(self):
        bus.ensure_started()
        self.addCleanup(bus.stop)
        bus.subscribe('event.dashboard_changed', self.server.dashboard.notify)
        self.addCleanup(bus.unsubscribe, 'event.dashboard_changed', self.server.dashboard.notify)
        other = self.connect()
        store.hset('menu', 'mail', 1)
        for client in (self.client, other):
            self.wait_for(client, 'dashboard_status', lambda d: d['menu']['mail'] is True)
        other.disconnect()
        store.hset('player', 'gold', 9007199254740993)
        store.hdel('menu', 'mail')
        for client in (self.client, self.connect()):
            self.wait_for(client, 'dashboard_status', lambda d: d['menu']['mail'] is None
                          and d['player']['gold'] == '9007199254740993')

    def test_kill_revokes_playback_and_targets_only_owned_handle(self):
        proc = Mock()
        proc.poll.side_effect = lambda: 0 if proc.terminate.called else None
        self.driver._recorders.append(proc)
        self.driver._playback_token = 'active'
        with patch('hm.driver.macrorecorder.playback.revoke') as revoke, \
             patch.object(self.driver, 'stop_chromium') as stop_browser:
            result = self.client.emit('driver_command', {'driver': 'macro-recorder', 'action': 'kill'}, callback=True)
            self.assertTrue(result['ok'])
            self.wait_for(self.client, 'driver_status', lambda d: d['macro-recorder']['state'] == 'stopped' and proc.terminate.called)
            revoke.assert_called_once_with('active')
            proc.wait.assert_called_once()
            stop_browser.assert_not_called()

    def test_browser_opens_game_and_rejects_replaced_session(self):
        browser = Mock()
        open_game(Mock(browser=Mock(return_value=browser)), None)
        browser.get.assert_called_once_with(CONF.game.url)

        original, replacement = Mock(), Mock()
        control = self.server.dashboard.control
        with patch.object(self.driver, 'owned_browser', return_value=original):
            expected = control.reserve('chromium', 'kill')
        with patch.object(self.driver, 'owned_browser', return_value=replacement):
            control.execute('chromium', 'kill', expected)
        replacement.terminate.assert_not_called()
        self.assertIn('session changed', control.errors['chromium'])


class DriverResourceTests(unittest.TestCase):
    def process(self, pid, started, rss):
        return Mock(pid=pid, create_time=Mock(return_value=started), oneshot=nullcontext,
                    memory_info=Mock(return_value=Mock(rss=rss)), cpu_times=Mock(return_value=Mock(user=1, system=1)),
                    children=Mock(return_value=[]))

    def test_browser_counts_child_rss_and_samples_cpu_every_five_seconds(self):
        browser = self.process(10, 100, 200)
        renderer = self.process(11, 101, 300)
        browser.children.return_value = [renderer]
        sampler = ResourceSampler(include_children=True)
        with patch('hm.driver.control.psutil.Process', return_value=browser), \
             patch('hm.driver.control.psutil.cpu_count', return_value=4), \
             patch('hm.driver.control.time.monotonic', side_effect=[0, 4.99, 5]):
            self.assertEqual(sampler.snapshot(10, 100), {'memory': 500})
            browser.cpu_times.return_value.user = 2
            renderer.cpu_times.return_value.system = 4
            renderer.memory_info.return_value.rss = 400
            self.assertEqual(sampler.snapshot(10, 100), {'memory': 500})
            self.assertEqual(sampler.snapshot(10, 100), {'memory': 600, 'cpu': 20.0})
        self.assertEqual(browser.children.call_count, 2)
        browser.children.assert_called_with(recursive=True)

    def test_recorder_excludes_children_and_discards_cache_on_pid_reuse_or_exit(self):
        recorder = self.process(20, 200, 150)
        replacement = self.process(20, 201, 250)
        sampler = ResourceSampler()
        with patch('hm.driver.control.psutil.Process', side_effect=[recorder, replacement, replacement]), \
             patch('hm.driver.control.time.monotonic', side_effect=[0, 1, 2]):
            self.assertEqual(sampler.snapshot(20, 200), {'memory': 150})
            self.assertEqual(sampler.snapshot(20, 201), {'memory': 250})
            self.assertEqual(sampler.snapshot(None, None), {})
            self.assertEqual(sampler.snapshot(20, 201), {'memory': 250})
        recorder.children.assert_not_called()
        replacement.children.assert_not_called()

    def test_lost_process_clears_metrics_and_recovers_without_stale_baseline(self):
        process = self.process(30, 300, 100)
        sampler = ResourceSampler()
        process.memory_info.side_effect = [Mock(rss=100), psutil.AccessDenied(30), Mock(rss=120)]
        with patch('hm.driver.control.psutil.Process', return_value=process), \
             patch('hm.driver.control.time.monotonic', side_effect=[0, 5, 6, 10]):
            self.assertEqual(sampler.snapshot(30, 300), {'memory': 100})
            self.assertEqual(sampler.snapshot(30, 300), {})
            self.assertEqual(sampler.snapshot(30, 300), {})
            self.assertEqual(sampler.snapshot(30, 300), {'memory': 120})


class DriverDetailsTests(unittest.TestCase):
    def test_recorder_reports_script_only_during_playback(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(paths__data_dir=str(root), DEFAULT__resolution='fixture'))
        script = root / 'fixture' / 'example.mrf'
        script.parent.mkdir()
        script.touch()
        driver = DriverInterface()
        proc = Mock(poll=Mock(return_value=None))

        def finish(*args, **kwargs):
            self.assertEqual(driver.recorder_status(), ([proc], True, str(script)))
            return 'finished', 1

        with patch.object(state, 'STOP_SIGNALED', False), \
             patch('hm.driver.macrorecorder.run_handle_events'), \
             patch('hm.driver.macrorecorder.playback') as playback, \
             patch('hm.driver.macrorecorder.subprocess.Popen', return_value=proc) as popen:
            playback.wait_for_completion.side_effect = finish
            self.assertEqual(driver.play_action('example'), 1)
            self.assertEqual(popen.call_args.args[0], [CONF.driver.path, '-play', str(script)])
        self.assertEqual(driver.recorder_status(), ([proc], False, None))

    def test_read_only_probe_does_not_open_or_switch_tabs(self):
        session = Mock(selenium=None)
        self.assertIsNone(page_details(session, None))
        session.selenium = Mock(window_handles=['tab-1', 'tab-2'], current_url='https://example.test/')
        self.assertEqual(page_details(session, None), {'tabs': 2, 'url': 'https://example.test/'})
        del session.selenium.current_url
        with patch.object(type(session.selenium), 'current_url', new_callable=PropertyMock, create=True,
                          side_effect=NoSuchWindowException):
            self.assertEqual(page_details(session, None), {'tabs': 2})
        session.browser.assert_not_called()
        self.assertEqual(session.selenium.mock_calls, [])

    def test_probe_skips_an_inflight_command_and_never_spawns(self):
        driver = DriverInterface()
        browser = Mock()
        with patch.object(driver, 'owned_browser', return_value=browser), patch.object(driver, '_spawn_worker') as spawn:
            self.assertIsNone(driver.page_details(browser))
            spawn.assert_not_called()
        probe = Mock(side_effect=lambda: driver.page_details(browser))
        with driver._requests, patch.object(driver, 'request') as request:
            thread = threading.Thread(target=probe)
            thread.start()
            thread.join(1)
            self.assertFalse(thread.is_alive(), 'The probe waited for another Selenium command')
            request.assert_not_called()

    def test_timeout_stops_worker_and_discards_the_channel(self):
        driver = DriverInterface()
        worker = driver.selenium_worker = Mock()
        stop = driver._stop_event = Event()
        channel = driver._commands = Mock()
        worker.is_alive.side_effect = lambda: not stop.is_set()
        browser = Mock()
        with patch.object(driver, 'owned_browser', return_value=browser):
            self.assertIsNone(driver.page_details(browser, timeout=0))
        self.assertEqual(channel.send.call_args.args[0]['command'], 'page_details')
        browser.terminate.assert_called_once()
        channel.close.assert_called_once()
        self.assertIsNone(driver.selenium_worker)
        self.assertIsNone(driver._commands)

    def test_playback_flag_controls_sampling_and_keeps_last_details(self):
        control = DriverControl()
        browser = psutil.Process(os.getpid())
        driver = DriverInterface()
        clock = Mock()

        def sample(now):
            clock.monotonic.return_value = now
            control.snapshot(refresh_page=True)
            return control.snapshot()['chromium']

        def run_inline(target, args, **kwargs):
            return Mock(start=lambda: target(*args))

        with config_overrides(driver__probe_while_playing=False), \
             patch('hm.driver.control.player', driver), patch('hm.driver.control.time', clock), \
             patch('hm.driver.control.threading', Mock(Thread=run_inline)), \
             patch('hm.driver.control.find_process', return_value=('stopped', None)), \
             patch.object(driver, 'owned_browser', return_value=browser), \
             patch.object(driver, 'page_details', return_value={'tabs': 1}) as probe:
            self.assertEqual(sample(0)['tabs'], 1)
            self.assertEqual(sample(4)['tabs'], 1)
            probe.assert_called_once_with(browser, timeout=3)
            driver._playback_token = 'active'
            probe.return_value = {'tabs': 3}
            self.assertEqual(sample(40)['tabs'], 1)
            probe.assert_called_once()
            with config_overrides(driver__probe_while_playing=True):
                self.assertEqual(sample(41)['tabs'], 3)
                self.assertEqual(sample(70)['tabs'], 3)
                self.assertEqual(probe.call_count, 2)
                self.assertEqual(sample(71)['tabs'], 3)
                self.assertEqual(probe.call_count, 3)
                probe.assert_called_with(browser, timeout=10)
            driver._playback_token = None
            sample(76)
            probe.assert_called_with(browser, timeout=3)

    def test_unmanaged_browser_pid_is_not_the_renderer(self):
        executable = os.path.abspath('chromium.exe')
        renderer = Mock(info={'name': 'chromium.exe'}, exe=Mock(return_value=executable),
                        cmdline=Mock(return_value=[executable, '--type=renderer']))
        browser = Mock(info={'name': 'chromium.exe'}, exe=Mock(return_value=executable),
                       cmdline=Mock(return_value=[executable]))
        with patch('hm.driver.control.psutil.process_iter', return_value=[renderer, browser]):
            self.assertEqual(find_process(executable, chromium=True), ('unmanaged', browser))
