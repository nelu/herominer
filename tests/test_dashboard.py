from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from hm import playback
from hm.config.opts import CONF
from hm.utils import store
from tests.config_helpers import config_overrides
from hm.web import WebServer


class DashboardTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db_path = root / 'profile' / 'state.db'
        self.enterContext(config_overrides(paths__profile_dir=str(self.db_path.parent),
                                          paths__input_http_dir=str(root / 'runs')))
        self.addCleanup(store.reset_connections)
        self.client = WebServer().app.test_client()

    def snapshot(self):
        return self.client.get('/api/v1/dashboard/status')

    def test_dashboard_subscribes_and_keeps_tasks_navigation(self):
        page = self.client.get('/').get_data(as_text=True)
        for label in ('Player Overview', 'Gold', 'Energy', 'Mail', 'Special Events', 'Season Events'):
            self.assertIn(label, page)
        self.assertIn('dashboard_subscribe', page)
        self.assertIn('driver_command', page)
        self.assertNotIn('/api/v1/dashboard/status', page)
        self.assertIn('href="/tasks/"', page)
        self.assertNotIn('Tasks Overview', page)

    def test_fresh_profile_snapshot_does_not_initialize_storage_or_playback(self):
        with patch.object(playback, 'begin', side_effect=AssertionError('unexpected playback')):
            response = self.snapshot()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.get_json(), {
            'player': {'gold': None, 'energy': None},
            'menu': {'mail': None, 'special-events': None, 'season-events': None},
        })
        self.assertFalse(self.db_path.parent.exists())

    def test_snapshot_uses_macro_stats_and_reflects_cleared_marker(self):
        token = playback.begin(30)
        self.addCleanup(playback.release, token)
        playback.arm(token)
        session = self.client.get('/api/v1/input/session', base_url='http://127.0.0.1')
        self.assertEqual(ET.fromstring(session.data).findtext('token'), token)

        def send_stats(set_name, pairs):
            response = self.client.get(
                f'/api/v1/input/stats?run={token}&call={set_name}&set={set_name}&{pairs}',
                base_url='http://127.0.0.1',
            )
            self.assertEqual(ET.fromstring(response.data).findtext('ok'), '1', response.data)

        send_stats('player', 'k1=gold&v1=123456789012345678&k2=energy&v2=0&k3=private&v3=123')
        send_stats('menu', 'k1=mail&v1=12x34&k2=special-events&v2=&k3=season-events&v3=0')
        self.assertEqual(self.snapshot().get_json(), {
            'player': {'gold': '123456789012345678', 'energy': '0'},
            'menu': {'mail': True, 'special-events': False, 'season-events': False},
        })
        store.hdel('menu', 'mail')
        self.assertIsNone(self.snapshot().get_json()['menu']['mail'])

    def test_expired_data_is_hidden_without_pruning(self):
        store.hset('menu', 'mail', 1)
        store.conn().execute('insert into hash_meta values (?, ?)', ('menu', time.time() - 1))
        self.assertIsNone(self.snapshot().get_json()['menu']['mail'])
        self.assertIsNotNone(store.conn().execute("select 1 from hash_field where name='menu'").fetchone())

    def test_runtime_config_endpoint_updates_hot_option(self):
        old = CONF.game.url
        self.addCleanup(lambda: CONF.set_override('url', old, group='game'))

        response = self.client.put('/configuration/runtime', json={
            'group': 'game', 'name': 'url', 'value': 'https://web.example/',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(CONF.game.url, 'https://web.example/')
        self.assertEqual(response.get_json()['changes'][0]['name'], 'url')

    def test_runtime_config_endpoint_rejects_restart_required(self):
        response = self.client.put('/configuration/runtime', json={
            'group': 'paths', 'name': 'data_dir', 'value': 'elsewhere',
        })

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()['scope'], 'app')

    def test_invalid_database_reports_unavailable(self):
        self.db_path.parent.mkdir()
        self.db_path.write_text('broken database', encoding='utf-8')
        response = self.snapshot()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.get_json(), {'error': 'dashboard_unavailable'})
