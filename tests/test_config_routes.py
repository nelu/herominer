import json
import tempfile
import unittest
from pathlib import Path

from hm import jobs
from hm.config.opts import CONF
from hm.config.runtime import config_manager
from hm.driver.config import (ConfigNameError, JSONConfig, config_file,
                              resolve_config_name)
from hm.tasks import helper
from hm.utils import store
from tests.config_helpers import config_overrides


class ConfigFileTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config_dir = root / 'config'
        self.enterContext(config_overrides(paths__config_dir=str(self.config_dir),
                                           paths__profile_dir=str(root / 'profile')))
        self.addCleanup(store.reset_connections)

    def test_rejects_names_outside_the_config_directory(self):
        for name in ('', '.', '..', '../escape.json', '..\\escape.json',
                     'C:\\escape.json', 'C:escape.json', 'foo/bar.json',
                     'CON', 'CON.json', 'game.json:stream', 'game.json ',
                     'reserved<.json', '\x01.json'):
            with self.subTest(name=name):
                with self.assertRaises(ConfigNameError):
                    config_file(name)
        self.assertFalse((Path(CONF.paths.config_dir).parent / 'escape.json').exists())

    def test_accepts_plain_names(self):
        path = config_file('game.json')
        self.assertEqual(path.parent, Path(CONF.paths.config_dir).resolve())
        self.assertEqual(path.name, 'game.json')

    def test_resolves_existing_text_name_and_defaults_bare_names_to_json(self):
        self.assertEqual(resolve_config_name('heroes-grow-list'), 'heroes-grow-list')
        self.assertEqual(resolve_config_name('game'), 'game.json')
        self.assertEqual(resolve_config_name('game.json'), 'game.json')


class ConfigRouteTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(config_overrides(
            paths__config_dir=str(root / 'config'),
            paths__profile_dir=str(root / 'profile'),
        ))
        store.reset_connections()
        jobs.set_runner(None)
        helper.CONFIG.clear()
        self.addCleanup(store.reset_connections)
        from hm.web.server import WebServer
        self.client = WebServer().app.test_client()

    @property
    def config_dir(self):
        return Path(CONF.paths.config_dir)

    def write(self, name, data):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        path = self.config_dir / name
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    def test_route_rejects_drive_and_reserved_names(self):
        for url in ('C%3A%5Cescape.json', 'CON.json', 'game.json%3Astream',
                    'reserved%3C.json'):
            with self.subTest(url=url):
                response = self.client.get(f'/configuration/{url}')
                self.assertEqual(response.status_code, 400, response.get_json())

    def test_create_rejects_invalid_name(self):
        response = self.client.post('/configuration/',
                                    json={'name': 'C:\\escape.json', 'content': {}})
        self.assertEqual(response.status_code, 400, response.get_json())
        self.assertFalse((self.config_dir.parent / 'escape.json').exists())

    def test_update_rejects_invalid_task_fields_before_writing(self):
        original = {'tasks': {'demo': {'function': 'game.demo', 'interval': '1 hour'}}}
        path = self.write('game.json', original)
        for bad in (
            {'tasks': {'demo': {'function': 'game.demo', 'interval': 'not-a-duration'}}},
            {'tasks': {'demo': {'function': 'game.demo', 'at': 'not-a-time'}}},
            {'tasks': {'demo': {'function': 42, 'interval': 60}}},
            {'tasks': {'demo': {'function': 'game.demo', 'args': 'nope'}}},
            {'tasks': []},
        ):
            with self.subTest(bad=bad):
                response = self.client.put('/configuration/game.json', json=bad)
                self.assertEqual(response.status_code, 400, response.get_json())
                self.assertEqual(json.loads(path.read_text(encoding='utf-8')), original)

    def test_valid_update_is_written(self):
        data = {'tasks': {'demo': {'function': 'game.demo', 'interval': '5 minutes'}}}
        response = self.client.put('/configuration/game.json', json=data)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(JSONConfig('game.json'), data)

    def test_text_config_is_read_and_written(self):
        from hm.config import paths
        original = (paths.DEFAULT_CONFIG_DIR / 'heroes-grow-list').read_text(encoding='utf-8')

        response = self.client.get('/configuration/heroes-grow-list')
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json(), {'content': original})

        response = self.client.put('/configuration/heroes-grow-list',
                                   json={'content': 'elmir\n', 'format': 'text', 'extra': 1})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual((self.config_dir / 'heroes-grow-list').read_text(encoding='utf-8'),
                         'elmir\n')
        self.assertEqual(self.client.get('/configuration/heroes-grow-list').get_json(),
                         {'content': 'elmir\n'})

    def test_text_config_rejects_non_text_format(self):
        response = self.client.put('/configuration/heroes-grow-list',
                                   json={'content': 'x', 'format': 'json'})
        self.assertEqual(response.status_code, 400, response.get_json())

    def test_delete_resets_text_config_to_an_empty_file(self):
        response = self.client.delete('/configuration/heroes-grow-list')
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual((self.config_dir / 'heroes-grow-list').read_text(encoding='utf-8'), '')
        self.assertEqual(self.client.get('/configuration/heroes-grow-list').get_json(),
                         {'content': ''})

    def test_create_rejects_non_json_name(self):
        response = self.client.post('/configuration/',
                                    json={'name': 'heroes-grow-list', 'content': {}})
        self.assertEqual(response.status_code, 400, response.get_json())

    def test_runtime_snapshot_has_resolved_current_and_default_values(self):
        from hm.config import paths

        response = self.client.get('/configuration/runtime')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        snapshot = response.get_json()
        self.assertEqual(set(snapshot), {'revision', 'hot', 'values', 'options'})
        options = {(item['group'], item['name']): item for item in snapshot['options']}
        setting = options['paths', 'config_dir']
        self.assertEqual(Path(setting['value']), self.config_dir)
        self.assertEqual(Path(setting['default']), paths.get_app_dir() / 'data' / 'config')
        self.assertEqual(setting['env'], 'HM_CONFIG_DIR')
        self.assertEqual(setting['restart'], 'app')
        self.assertEqual(options['browser', 'binary']['restart'], 'worker')
        self.assertTrue(options['game', 'url']['hot'])

    def test_runtime_pushes_to_subscribers_only_and_unsubscribes(self):
        from hm.web.websocket_server import SocketIOWebServer
        self.enterContext(config_overrides(game__url='https://before.example/'))
        server = SocketIOWebServer()
        self.addCleanup(server.stop)
        subscribed = server.socketio.test_client(server.app)
        other = server.socketio.test_client(server.app)

        def values():
            return [event['args'][0]['values']['game.url'] for event in subscribed.get_received()
                    if event['name'] == 'configuration_snapshot']

        subscribed.emit('configuration_subscribe')
        self.assertEqual(values(), ['https://before.example/'])
        self.client.put('/configuration/runtime', json={'group': 'game', 'name': 'url', 'value': 'https://after.example/'})
        self.assertEqual(values(), ['https://after.example/'])
        self.assertEqual(other.get_received(), [])
        subscribed.emit('configuration_unsubscribe')
        config_manager.update('game', 'url', 'https://later.example/')
        self.assertEqual(values(), [])

    def test_default_catalog_configs_pass_validation(self):
        from hm.config import paths
        from hm.tasks.catalog import validate_config
        for path in Path(paths.DEFAULT_CONFIG_DIR).glob('*.json'):
            if path.name == 'api_response.json':
                continue
            with self.subTest(name=path.name):
                validate_config(path.name, json.loads(path.read_text(encoding='utf-8')))


if __name__ == '__main__':
    unittest.main()
