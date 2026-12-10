import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from hm import settings
from hm.driver import DriverInterface
from hm.driver.control import open_game_url
from hm.utils import store
from hm.utils.bus import bus
from hm.web.websocket_server import SocketIOWebServer


class LiveDashboardTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(settings, 'STATE_DB_PATH', root / 'state.db'))
        self.addCleanup(store.reset_connections)
        self.driver = DriverInterface()
        self.enterContext(patch('hm.driver.control.player', self.driver))
        self.enterContext(patch('hm.driver.control.detected', return_value='stopped'))
        self.server = SocketIOWebServer()
        self.addCleanup(self.server.stop)
        self.client = self.connect()

    def connect(self):
        client = self.server.socketio.test_client(self.server.app)
        self.addCleanup(lambda: client.is_connected() and client.disconnect())
        client.emit('dashboard_subscribe')
        return client

    def wait_for(self, client, event, predicate):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            for packet in client.get_received():
                if packet['name'] == event and predicate(packet['args'][0]):
                    return
            time.sleep(.02)
        self.fail(f'No matching {event} broadcast')

    def test_idle_launch_duplicate_external_exit_and_unmanaged_kill(self):
        other = self.connect()
        release = threading.Event()
        proc = Mock()
        proc.poll.return_value = None

        def launch(argv):
            self.assertEqual(argv, [settings.ACTION_DRIVER_LOCATION])
            release.wait(2)
            return proc

        command = {'driver': 'macro-recorder', 'action': 'start'}
        with patch.object(self.driver, 'is_running', return_value=None), \
             patch('hm.driver.macrorecorder.subprocess.Popen', side_effect=launch) as popen:
            self.assertTrue(self.client.emit('driver_command', command, callback=True)['ok'])
            self.assertFalse(other.emit('driver_command', command, callback=True)['ok'])
            release.set()
            for client in (self.client, other):
                self.wait_for(client, 'driver_status', lambda d: d['macro-recorder']['state'] == 'running')
            popen.assert_called_once()
        proc.poll.return_value = 0
        self.wait_for(other, 'driver_status', lambda d: d['macro-recorder']['state'] == 'stopped')
        with patch('hm.driver.control.detected', return_value='unmanaged'):
            self.assertFalse(other.emit('driver_command', {**command, 'action': 'kill'}, callback=True)['ok'])
        proc.terminate.assert_not_called()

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
        with patch.object(self.driver, 'browser', return_value=browser):
            open_game_url(None, None, 30)
        browser.get.assert_called_once_with(settings.APP_GAME_URL)

        original, replacement = Mock(), Mock()
        control = self.server.dashboard.control
        with patch.object(self.driver, 'owned_browser', return_value=original):
            expected = control.reserve('chromium', 'kill')
        with patch.object(self.driver, 'owned_browser', return_value=replacement):
            control.execute('chromium', 'kill', expected)
        replacement.terminate.assert_not_called()
        self.assertIn('session changed', control.errors['chromium'])
